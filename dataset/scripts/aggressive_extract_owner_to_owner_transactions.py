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
    from dataset.scripts.download_contract_transactions import _normalize_address
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html
else:
    from dataset.scripts.download_contract_transactions import _normalize_address
    from dataset.scripts.render_user_interaction_graph import render_user_graph_html

DEFAULT_INPUT = "json/agent_owner_interactions.json"
DEFAULT_OUTPUT = "json/owner_to_owner_interactions.json"
DEFAULT_GRAPH_OUTPUT = "json/owner_to_owner_interaction_graph.json"
DEFAULT_HTML_OUTPUT = "html/owner_to_owner_interaction_graph.html"
DEFAULT_MAX_NODES = 250
DEFAULT_MIN_EDGE_COUNT = 1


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


def filter_owner_to_owner_interactions(payload: dict[str, Any]) -> dict[str, Any]:
    owner_to_agent_ids = _owner_to_agent_ids(payload)
    owner_addresses = set(owner_to_agent_ids.keys())

    filtered: list[dict[str, Any]] = []
    for record in payload.get("interactions", []):
        source = _normalize_address(record.get("source"))
        target = _normalize_address(record.get("target"))
        if source is None or target is None:
            continue
        if source not in owner_addresses or target not in owner_addresses:
            continue
        filtered.append(
            {
                **record,
                "source": source,
                "target": target,
                "source_agent_ids": sorted(owner_to_agent_ids[source]),
                "target_agent_ids": sorted(owner_to_agent_ids[target]),
            }
        )

    graph = build_owner_to_owner_graph(filtered, owner_to_agent_ids)
    return {
        "source": "owner-to-owner-interactions",
        "interaction_transaction_count": len(filtered),
        "owner_vertex_count": len(graph["vertices"]),
        "owner_edge_count": len(graph["edges"]),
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
    html_output_path: str | None = DEFAULT_HTML_OUTPUT,
    max_nodes: int = DEFAULT_MAX_NODES,
    min_edge_count: int = DEFAULT_MIN_EDGE_COUNT,
) -> tuple[dict[str, Any], str | None]:
    payload = filter_owner_to_owner_interactions(_load_json(input_path))
    _save_json(output_path, payload)
    _save_json(graph_output_path, payload["graph"])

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
    args = parser.parse_args()

    html_output = args.html_output or None
    payload, rendered_html = extract_and_render_owner_to_owner_interactions(
        input_path=args.input,
        output_path=args.output,
        graph_output_path=args.graph_output,
        html_output_path=html_output,
        max_nodes=args.max_nodes,
        min_edge_count=args.min_edge_count,
    )
    print(
        f"Saved {payload['interaction_transaction_count']} owner-to-owner interactions and "
        f"{payload['owner_edge_count']} graph edges"
    )
    if rendered_html is not None:
        print(f"Rendered owner-to-owner interaction graph to {rendered_html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())