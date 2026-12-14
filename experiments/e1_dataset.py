"""E1: characterize the frozen owner-level interaction graph and cleaning audit."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from experiments.common import ExperimentResult, distribution, load_json, ratio
from experiments.graphs import load_observed_graph, strongly_connected_components, weak_components


def run(graph_path: Path, quality_path: Path) -> ExperimentResult:
    graph, _addresses, payload = load_observed_graph(graph_path)
    quality = load_json(quality_path)
    if not isinstance(quality, Mapping):
        raise ValueError("data-quality report must be a JSON object")
    raw_vertices = payload.get("vertices", [])
    raw_edges = payload.get("edges", [])
    vertices = [vertex for vertex in raw_vertices if isinstance(vertex, Mapping)]
    edges = [edge for edge in raw_edges if isinstance(edge, Mapping)]
    edge_pairs = {(str(edge["source"]).lower(), str(edge["target"]).lower()) for edge in edges}
    reciprocal_edges = sum(1 for source, target in edge_pairs if (target, source) in edge_pairs)
    out_degree: dict[str, int] = {str(vertex["id"]).lower(): 0 for vertex in vertices}
    in_degree = dict(out_degree)
    for source, target in edge_pairs:
        out_degree[source] = out_degree.get(source, 0) + 1
        in_degree[target] = in_degree.get(target, 0) + 1
    weak = weak_components(graph)
    strong = strongly_connected_components(graph)
    agent_counts = {str(vertex["id"]).lower(): int(vertex.get("agent_count", 0)) for vertex in vertices}
    multiagent = {address for address, count in agent_counts.items() if count > 1}
    multiagent_transactions = 0
    multiagent_value = 0
    for edge in edges:
        if str(edge["source"]).lower() in multiagent or str(edge["target"]).lower() in multiagent:
            multiagent_transactions += int(edge.get("count", 0))
            multiagent_value += int(edge.get("total_value_wei", 0))
    total_transactions = sum(int(edge.get("count", 0)) for edge in edges)
    total_value = sum(int(edge.get("total_value_wei", 0)) for edge in edges)
    temporal_growth = _temporal_growth(edges)
    summary = {
        "vertices": len(vertices),
        "directed_edges": len(edges),
        "aggregated_transactions": total_transactions,
        "total_value_wei": total_value,
        "weak_components": len(weak),
        "largest_weak_component_vertices": len(weak[0]) if weak else 0,
        "strong_components": len(strong),
        "largest_strong_component_vertices": len(strong[0]) if strong else 0,
        "reciprocal_directed_edge_fraction": ratio(reciprocal_edges, len(edge_pairs)),
        "owners_with_multiple_agents": len(multiagent),
        "owners_with_multiple_agents_fraction": ratio(len(multiagent), len(vertices)),
        "transactions_touching_multiagent_owner_fraction": ratio(multiagent_transactions, total_transactions),
        "value_touching_multiagent_owner_fraction": ratio(multiagent_value, total_value),
        "in_degree": distribution(in_degree.values()),
        "out_degree": distribution(out_degree.values()),
        "agents_per_owner": distribution(agent_counts.values()),
        "transactions_per_edge": distribution(int(edge.get("count", 0)) for edge in edges),
        "edge_capacity_wei": distribution(int(edge.get("total_value_wei", 0)) for edge in edges),
        "data_quality": quality.get("summary", {}),
        "unavailable_fields": ["internal-call classification"],
    }
    raw = {
        "summary": summary,
        "weak_component_sizes": [len(component) for component in weak],
        "strong_component_sizes": [len(component) for component in strong],
        "temporal_growth": temporal_growth,
        "cleaning_filter_stages": quality.get("filter_stages", []),
    }
    return ExperimentResult(raw, summary)


def _temporal_growth(edges: list[Mapping[str, object]]) -> list[dict[str, int]]:
    if not edges:
        return []
    first = min(int(edge["first_block"]) for edge in edges)
    last = max(int(edge["last_block"]) for edge in edges)
    span = max(1, last - first + 1)
    output: list[dict[str, int]] = []
    for index in range(1, 11):
        boundary = first + (span * index) // 10 - 1
        present = [edge for edge in edges if int(edge["first_block"]) <= boundary]
        vertices = {str(edge[endpoint]).lower() for edge in present for endpoint in ("source", "target")}
        output.append({"block": boundary, "vertices": len(vertices), "edges": len(present)})
    return output
