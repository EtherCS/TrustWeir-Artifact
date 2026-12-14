#!/usr/bin/env python3
"""Extract transactions whose caller and callee both own registered agents."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    from dataset.scripts.download_agent_owner_interactions import (
        IDENTITY_REGISTRY_ADDRESS,
        REPUTATION_REGISTRY_ADDRESS,
        ZERO_ADDRESS,
    )
    from dataset.scripts.download_contract_transactions import _normalize_address
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html
else:
    from dataset.scripts.download_agent_owner_interactions import (
        IDENTITY_REGISTRY_ADDRESS,
        REPUTATION_REGISTRY_ADDRESS,
        ZERO_ADDRESS,
    )
    from dataset.scripts.download_contract_transactions import _normalize_address
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html

DEFAULT_INPUT = "json/agent_owner_interactions.json"
DEFAULT_OUTPUT = "json/owner_to_owner_interactions.json"
DEFAULT_GRAPH_OUTPUT = "json/owner_to_owner_interaction_graph.json"
DEFAULT_QUALITY_REPORT_OUTPUT = "json/owner_to_owner_data_quality_report.json"
DEFAULT_HTML_OUTPUT = "html/owner_to_owner_interaction_graph.html"
DEFAULT_MAX_NODES = 250
DEFAULT_MIN_EDGE_COUNT = 1
DEAD_ADDRESS = "0x000000000000000000000000000000000000dead"
DEFAULT_EXCLUDED_ADDRESSES = frozenset(
    {
        ZERO_ADDRESS,
        DEAD_ADDRESS,
        IDENTITY_REGISTRY_ADDRESS,
        REPUTATION_REGISTRY_ADDRESS,
    }
)


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _save_json(path: str, payload: Any) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _owner_to_agent_ids(payload: dict[str, Any]) -> dict[str, set[int]]:
    owners: dict[str, set[int]] = defaultdict(set)
    for item in payload.get("ownership_intervals", []):
        owner = _normalize_address(item.get("owner"))
        agent_id = item.get("agent_id")
        if owner is None or agent_id is None:
            continue
        owners[owner].add(int(agent_id))
    return owners


def _interaction_value_wei(record: dict[str, Any]) -> int | None:
    value = record.get("value_wei")
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _binary_status(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "success", "succeeded", "ok"}:
            return True
        if normalized in {"0", "false", "failure", "failed", "error", "reverted"}:
            return False
    return None


def _interaction_succeeded(record: dict[str, Any]) -> bool | None:
    explicit_status = _binary_status(record.get("transaction_succeeded"))
    if explicit_status is not None:
        return explicit_status

    receipt_status = _binary_status(record.get("txreceipt_status"))
    if receipt_status is None:
        receipt_status = _binary_status(record.get("receipt_status"))
    is_error = _binary_status(record.get("isError"))
    if is_error is None:
        is_error = _binary_status(record.get("is_error"))
    if receipt_status is False or is_error is True:
        return False
    if receipt_status is True or is_error is False:
        return True
    return None


def _statistics(records: list[dict[str, Any]]) -> dict[str, int]:
    values = [_interaction_value_wei(item["record"]) for item in records]
    return {
        "transactions": len(records),
        "value_wei": sum(value for value in values if value is not None),
    }


def _normalized_excluded_addresses(additional_addresses: set[str] | None) -> set[str]:
    excluded = set(DEFAULT_EXCLUDED_ADDRESSES)
    for address in additional_addresses or set():
        normalized = _normalize_address(address)
        if normalized is None:
            raise ValueError(f"Invalid excluded address: {address!r}")
        excluded.add(normalized)
    return excluded


def filter_owner_to_owner_interactions(
    payload: dict[str, Any],
    *,
    excluded_addresses: set[str] | None = None,
) -> dict[str, Any]:
    owner_to_agent_ids = _owner_to_agent_ids(payload)
    owner_addresses = set(owner_to_agent_ids.keys())
    excluded = _normalized_excluded_addresses(excluded_addresses)
    working = [
        {
            "record": record,
            "source": _normalize_address(record.get("source")),
            "target": _normalize_address(record.get("target")),
        }
        for record in payload.get("interactions", [])
    ]
    stages: list[dict[str, Any]] = []

    def apply_filter(name: str, reason: str, reject: Any) -> None:
        nonlocal working
        before = _statistics(working)
        retained: list[dict[str, Any]] = []
        removed: list[dict[str, Any]] = []
        for item in working:
            (removed if reject(item) else retained).append(item)
        after = _statistics(retained)
        stages.append(
            {
                "filter": name,
                "exclusion_reason": reason,
                "before": before,
                "removed": _statistics(removed),
                "after": after,
            }
        )
        working = retained

    apply_filter(
        "valid_endpoints",
        "invalid_endpoint",
        lambda item: item["source"] is None or item["target"] is None,
    )
    apply_filter(
        "active_market_addresses",
        "excluded_address",
        lambda item: item["source"] in excluded or item["target"] in excluded,
    )
    apply_filter(
        "owner_to_owner",
        "non_owner_endpoint",
        lambda item: item["source"] not in owner_addresses or item["target"] not in owner_addresses,
    )
    owner_to_owner_statistics = _statistics(working)
    apply_filter(
        "successful_transactions",
        "failed_or_reverted",
        lambda item: _interaction_succeeded(item["record"]) is False,
    )
    apply_filter(
        "distinct_endpoints",
        "self_loop",
        lambda item: item["source"] == item["target"],
    )
    apply_filter(
        "positive_value",
        "zero_negative_or_invalid_value",
        lambda item: (_interaction_value_wei(item["record"]) or 0) <= 0,
    )
    filtered = [
        {
            **item["record"],
            "source": item["source"],
            "target": item["target"],
            "source_agent_ids": sorted(owner_to_agent_ids[item["source"]]),
            "target_agent_ids": sorted(owner_to_agent_ids[item["target"]]),
        }
        for item in working
    ]
    graph = build_owner_to_owner_graph(filtered, owner_to_agent_ids)
    input_statistics = stages[0]["before"] if stages else {"transactions": 0, "value_wei": 0}
    retained_statistics = _statistics(working)
    quality_report = {
        "schema": "trustweir-owner-interaction-data-quality/v1",
        "policy": {
            "excluded_addresses": sorted(excluded),
            "failed_or_reverted_transactions": "excluded",
            "unknown_execution_status": "retained_and_counted",
            "self_loops": "excluded",
            "zero_negative_or_invalid_values": "excluded",
        },
        "summary": {
            "input": input_statistics,
            "owner_to_owner_candidates": owner_to_owner_statistics,
            "retained": retained_statistics,
            "excluded": {
                "transactions": input_statistics["transactions"] - retained_statistics["transactions"],
                "value_wei": input_statistics["value_wei"] - retained_statistics["value_wei"],
            },
            "retained_with_unknown_execution_status": sum(
                1 for item in working if _interaction_succeeded(item["record"]) is None
            ),
        },
        "filter_stages": stages,
        "graph": {
            "vertices": len(graph["vertices"]),
            "directed_edges": len(graph["edges"]),
        },
    }
    return {
        "source": "owner-to-owner-interactions",
        "interaction_transaction_count": len(filtered),
        "owner_vertex_count": len(graph["vertices"]),
        "owner_edge_count": len(graph["edges"]),
        "data_quality_report": quality_report,
        "interactions": filtered,
        "graph": graph,
    }


def build_owner_to_owner_graph(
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
            "is_agent_owner": True,
            "agent_ids": agent_ids,
            "agent_count": len(agent_ids),
        }

    for record in interactions:
        source = str(record["source"])
        target = str(record["target"])
        ensure_vertex(source)
        ensure_vertex(target)
        edge = edges.setdefault(
            (source, target),
            {
                "source": source,
                "target": target,
                "count": 0,
                "total_value_wei": 0,
                "transaction_hashes": [],
                "source_agent_ids": sorted(owner_to_agent_ids.get(source, set())),
                "target_agent_ids": sorted(owner_to_agent_ids.get(target, set())),
                "first_block": int(record.get("block_number", 0) or 0),
                "last_block": int(record.get("block_number", 0) or 0),
            },
        )
        edge["count"] += 1
        edge["total_value_wei"] += int(record.get("value_wei", 0) or 0)
        edge["transaction_hashes"].append(record.get("transaction_hash"))
        edge["first_block"] = min(edge["first_block"], int(record.get("block_number", 0) or 0))
        edge["last_block"] = max(edge["last_block"], int(record.get("block_number", 0) or 0))

    return {
        "vertex_count": len(vertices),
        "edge_count": len(edges),
        "vertices": sorted(vertices.values(), key=lambda item: item["id"]),
        "edges": sorted(edges.values(), key=lambda item: (item["source"], item["target"])),
    }


def extract_and_render_owner_to_owner_interactions(
    *,
    input_path: str,
    output_path: str,
    graph_output_path: str,
    quality_report_output_path: str | None = None,
    html_output_path: str | None = DEFAULT_HTML_OUTPUT,
    max_nodes: int = DEFAULT_MAX_NODES,
    min_edge_count: int = DEFAULT_MIN_EDGE_COUNT,
    excluded_addresses: set[str] | None = None,
) -> tuple[dict[str, Any], str | None]:
    payload = filter_owner_to_owner_interactions(
        _load_json(input_path),
        excluded_addresses=excluded_addresses,
    )
    _save_json(output_path, payload)
    _save_json(graph_output_path, payload["graph"])
    if quality_report_output_path:
        _save_json(quality_report_output_path, payload["data_quality_report"])

    rendered_html: str | None = None
    if html_output_path:
        rendered_html = str(
            render_user_graph_html(
                graph_path=graph_output_path,
                output_path=html_output_path,
                max_nodes=max_nodes,
                min_edge_count=min_edge_count,
            )
        )
    return payload, rendered_html


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Extract transactions from agent_owner_interactions.json whose caller and callee "
            "both own agents, and optionally render the resulting graph as HTML."
        )
    )
    parser.add_argument("--input", default=DEFAULT_INPUT, help="Input agent owner interactions JSON")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Output filtered interactions JSON")
    parser.add_argument("--graph-output", default=DEFAULT_GRAPH_OUTPUT, help="Output filtered graph JSON")
    parser.add_argument(
        "--quality-report-output",
        default=DEFAULT_QUALITY_REPORT_OUTPUT,
        help="Output data-quality report JSON; pass an empty string to skip the separate report",
    )
    parser.add_argument(
        "--html-output",
        default=DEFAULT_HTML_OUTPUT,
        help="Output HTML visualization path; pass an empty string to skip rendering",
    )
    parser.add_argument("--max-nodes", type=int, default=DEFAULT_MAX_NODES, help="Initial HTML node limit")
    parser.add_argument(
        "--min-edge-count",
        type=int,
        default=DEFAULT_MIN_EDGE_COUNT,
        help="Initial HTML edge-count filter",
    )
    parser.add_argument(
        "--excluded-address",
        action="append",
        default=[],
        help="Additional sink or protocol address to exclude; may be repeated",
    )
    args = parser.parse_args()

    html_output = args.html_output or None
    quality_report_output = args.quality_report_output or None
    payload, rendered_html = extract_and_render_owner_to_owner_interactions(
        input_path=args.input,
        output_path=args.output,
        graph_output_path=args.graph_output,
        quality_report_output_path=quality_report_output,
        html_output_path=html_output,
        max_nodes=args.max_nodes,
        min_edge_count=args.min_edge_count,
        excluded_addresses=set(args.excluded_address),
    )
    print(
        f"Saved {payload['interaction_transaction_count']} owner-to-owner interactions and "
        f"{payload['owner_edge_count']} graph edges"
    )
    if quality_report_output is not None:
        print(f"Saved data-quality report to {quality_report_output}")
    if rendered_html is not None:
        print(f"Rendered owner-to-owner interaction graph to {rendered_html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
