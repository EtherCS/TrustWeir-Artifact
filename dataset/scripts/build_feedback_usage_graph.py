#!/usr/bin/env python3
"""Build a feedback-only agent usage graph from reputation-registry transactions."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dataset.scripts.download_contract_transactions import _coerce_int, _normalize_address
else:
    from dataset.scripts.download_contract_transactions import _coerce_int, _normalize_address

DEFAULT_CONTRACT_TRANSACTIONS_INPUT = "contract_transactions.json"
DEFAULT_OWNER_INTERACTIONS_INPUT = "agent_owner_interactions.json"
DEFAULT_OUTPUT = "feedback_usage_graph.json"
REPUTATION_REGISTRY_ADDRESS = "0x8004baa17c55a88189ae136b182e5fda19de9b63"
GIVE_FEEDBACK_METHOD_ID = "0x3c036a7e"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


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


def _parse_ownership_intervals(payload: dict[str, Any]) -> dict[int, list[OwnershipInterval]]:
    intervals_by_agent: dict[int, list[OwnershipInterval]] = defaultdict(list)
    for item in payload.get("ownership_intervals", []):
        interval = OwnershipInterval(
            agent_id=int(item["agent_id"]),
            owner=str(item["owner"]).lower(),
            start_block=int(item["start_block"]),
            start_transaction_index=int(item["start_transaction_index"]),
            end_block=None if item["end_block"] is None else int(item["end_block"]),
            end_transaction_index=None if item["end_transaction_index"] is None else int(item["end_transaction_index"]),
        )
        intervals_by_agent[interval.agent_id].append(interval)
    for intervals in intervals_by_agent.values():
        intervals.sort(key=lambda item: (item.start_block, item.start_transaction_index))
    return intervals_by_agent


def _agent_owner_at(
    intervals_by_agent: dict[int, list[OwnershipInterval]],
    agent_id: int,
    block_number: int,
    transaction_index: int,
) -> str | None:
    for interval in intervals_by_agent.get(agent_id, []):
        if (block_number, transaction_index) < (interval.start_block, interval.start_transaction_index):
            continue
        if interval.end_block is not None and (block_number, transaction_index) >= (
            interval.end_block,
            interval.end_transaction_index or 0,
        ):
            continue
        return interval.owner
    return None


def _decode_give_feedback(tx: dict[str, Any]) -> dict[str, Any] | None:
    method_id = str(tx.get("methodId", "")).lower()
    if method_id != GIVE_FEEDBACK_METHOD_ID:
        return None
    receiver = _normalize_address(tx.get("to"))
    sender = _normalize_address(tx.get("from"))
    if receiver != REPUTATION_REGISTRY_ADDRESS or sender is None:
        return None
    input_data = tx.get("input")
    if not isinstance(input_data, str):
        return None
    normalized = input_data.lower()
    if not normalized.startswith(GIVE_FEEDBACK_METHOD_ID):
        return None
    body = normalized[10:]
    if len(body) < 64:
        return None
    agent_id = int(body[:64], 16)
    return {
        "transaction_hash": tx.get("hash"),
        "sender": sender,
        "agent_id": agent_id,
        "block_number": _coerce_int(tx.get("blockNumber")) or 0,
        "transaction_index": _coerce_int(tx.get("transactionIndex")) or 0,
        "time_stamp": _coerce_int(tx.get("timeStamp")),
    }


def build_feedback_usage_graph(
    contract_transactions_payload: dict[str, Any],
    owner_interactions_payload: dict[str, Any],
) -> dict[str, Any]:
    intervals_by_agent = _parse_ownership_intervals(owner_interactions_payload)
    vertices: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    feedback_events: list[dict[str, Any]] = []

    def ensure_vertex(address: str) -> None:
        if address in vertices:
            return
        owned_agents = sorted(
            agent_id
            for agent_id, intervals in intervals_by_agent.items()
            if any(interval.owner == address for interval in intervals)
        )
        vertices[address] = {
            "id": address,
            "is_agent_owner": bool(owned_agents),
            "agent_ids": owned_agents,
            "agent_count": len(owned_agents),
        }

    for tx in contract_transactions_payload.get("transactions", []):
        decoded = _decode_give_feedback(tx)
        if decoded is None:
            continue
        owner = _agent_owner_at(
            intervals_by_agent,
            decoded["agent_id"],
            decoded["block_number"],
            decoded["transaction_index"],
        )
        if owner is None or owner == ZERO_ADDRESS or owner == decoded["sender"]:
            continue

        event = {
            **decoded,
            "receiver": owner,
        }
        feedback_events.append(event)

        ensure_vertex(decoded["sender"])
        ensure_vertex(owner)
        edge = edges.setdefault(
            (decoded["sender"], owner),
            {
                "source": decoded["sender"],
                "target": owner,
                "count": 0,
                "feedback_transaction_hashes": [],
                "agent_ids": set(),
                "first_block": decoded["block_number"],
                "last_block": decoded["block_number"],
            },
        )
        edge["count"] += 1
        edge["feedback_transaction_hashes"].append(decoded["transaction_hash"])
        edge["agent_ids"].add(decoded["agent_id"])
        edge["first_block"] = min(edge["first_block"], decoded["block_number"])
        edge["last_block"] = max(edge["last_block"], decoded["block_number"])

    edge_list = [
        {
            **edge,
            "agent_ids": sorted(edge["agent_ids"]),
            "weight": edge["count"],
        }
        for edge in edges.values()
    ]

    return {
        "source": "feedback-only-usage-graph",
        "reputation_registry_address": REPUTATION_REGISTRY_ADDRESS,
        "method_id": GIVE_FEEDBACK_METHOD_ID,
        "feedback_event_count": len(feedback_events),
        "vertex_count": len(vertices),
        "edge_count": len(edge_list),
        "feedback_events": feedback_events,
        "vertices": sorted(vertices.values(), key=lambda item: item["id"]),
        "edges": sorted(edge_list, key=lambda item: (item["source"], item["target"])),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a feedback-only agent usage graph from giveFeedback transactions."
    )
    parser.add_argument(
        "--contract-transactions",
        default=DEFAULT_CONTRACT_TRANSACTIONS_INPUT,
        help="Input contract transactions JSON",
    )
    parser.add_argument(
        "--owner-interactions",
        default=DEFAULT_OWNER_INTERACTIONS_INPUT,
        help="Input owner interactions JSON with ownership intervals",
    )
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Output feedback-only graph JSON")
    args = parser.parse_args()

    payload = build_feedback_usage_graph(
        _load_json(args.contract_transactions),
        _load_json(args.owner_interactions),
    )
    _save_json(args.output, payload)
    print(
        f"Saved feedback-only usage graph with {payload['feedback_event_count']} feedback events, "
        f"{payload['vertex_count']} vertices, and {payload['edge_count']} edges"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
