"""E5: compare critical-edge depletion with equal-budget random depletion."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Mapping

from experiments.common import ExperimentResult, ratio
from experiments.graphs import edge_betweenness, load_observed_graph, random_strong_graph, reachable_pair_count, without_edges
from offchain.graph import TrustGraph


def run(graph_path: Path, config: Mapping[str, object], seed: int) -> ExperimentResult:
    observed, _addresses, _payload = load_observed_graph(graph_path)
    synthetic_sizes = [int(value) for value in config.get("synthetic_sizes", [])]
    out_degree = int(config.get("out_degree", 4))
    absolute_budgets = [int(value) for value in config.get("edge_budgets", [1, 2, 5, 10])]
    fractional_budgets = [float(value) for value in config.get("edge_budget_fractions", [])]
    random_trials = int(config.get("random_trials", 5))
    if random_trials <= 0 or any(value <= 0 for value in absolute_budgets) or any(not 0 < value <= 1 for value in fractional_budgets):
        raise ValueError("E5 budgets and random_trials must be positive; edge fractions must be at most one")
    graphs = [("observed", observed)]
    for index, size in enumerate(synthetic_sizes):
        graphs.append((f"synthetic-{size}", random_strong_graph(size, out_degree, seed + index + 1)))
    rows: list[dict[str, object]] = []
    top_edges: list[dict[str, object]] = []
    graph_metadata: list[dict[str, object]] = []
    for index, (name, graph) in enumerate(graphs):
        graph_rows, graph_top, metadata = _evaluate_graph(name, graph, absolute_budgets, fractional_budgets, random_trials, seed + index * 1009)
        rows.extend(graph_rows)
        top_edges.extend(graph_top)
        graph_metadata.append(metadata)
    observed_metadata = graph_metadata[0]
    observed_rows = [row for row in rows if row["graph"] == "observed"]
    summary = {
        "vertices": observed_metadata["vertices"],
        "directed_edges": observed_metadata["directed_edges"],
        "baseline_reachable_ordered_pairs": observed_metadata["baseline_reachable_ordered_pairs"],
        "graphs": graph_metadata,
        "measurements": len(rows),
        "maximum_targeted_displaced_pair_fraction": max((1.0 - float(row["targeted_reachable_fraction"]) for row in observed_rows), default=0.0),
        "maximum_random_mean_displaced_pair_fraction": max((1.0 - float(row["random_mean_reachable_fraction"]) for row in observed_rows), default=0.0),
        "note": "Every evaluated observed or synthetic topology is converted to unit edge capacity, so targeted and random attacks consume exactly the same capacity budget. Fractional budgets make robustness comparable across graph sizes.",
    }
    return ExperimentResult({"rows": rows, "top_edge_betweenness": top_edges}, summary)


def _evaluate_graph(name: str, graph: TrustGraph, absolute_budgets: list[int], fractional_budgets: list[float], random_trials: int, seed: int) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, object]]:
    unit_graph = without_edges(graph, set(), unit_capacity=True)
    all_edges = [(source, target) for source, target, _state in unit_graph.edges()]
    centrality = edge_betweenness(unit_graph)
    ranking = sorted(all_edges, key=lambda edge: (-centrality[edge], edge))
    baseline_pairs = reachable_pair_count(unit_graph)
    budgets = {min(value, len(all_edges)) for value in absolute_budgets}
    budgets.update(min(len(all_edges), max(1, round(fraction * len(all_edges)))) for fraction in fractional_budgets)
    rows: list[dict[str, object]] = []
    rng = random.Random(seed)
    for budget in sorted(budgets):
        targeted_removed = set(ranking[:budget])
        targeted_pairs = reachable_pair_count(without_edges(unit_graph, targeted_removed, unit_capacity=True))
        random_pairs: list[int] = []
        for _trial in range(random_trials):
            removed = set(rng.sample(all_edges, budget))
            random_pairs.append(reachable_pair_count(without_edges(unit_graph, removed, unit_capacity=True)))
        mean_random_pairs = sum(random_pairs) / len(random_pairs)
        rows.append(
            {
                "graph": name,
                "vertices": len(unit_graph.nodes()),
                "directed_edges": len(all_edges),
                "depleted_edges": budget,
                "depleted_edge_fraction": ratio(budget, len(all_edges)),
                "depleted_unit_capacity": budget,
                "baseline_reachable_pairs": baseline_pairs,
                "targeted_reachable_pairs": targeted_pairs,
                "targeted_reachable_fraction": ratio(targeted_pairs, baseline_pairs),
                "targeted_displaced_pairs": baseline_pairs - targeted_pairs,
                "random_mean_reachable_pairs": mean_random_pairs,
                "random_mean_reachable_fraction": ratio(mean_random_pairs, baseline_pairs),
                "random_mean_displaced_pairs": baseline_pairs - mean_random_pairs,
                "targeted_over_random_damage": ratio(baseline_pairs - targeted_pairs, baseline_pairs - mean_random_pairs),
                "targeted_edges": [f"{source}->{target}" for source, target in ranking[:budget]],
            }
        )
    metadata = {
        "graph": name,
        "vertices": len(unit_graph.nodes()),
        "directed_edges": len(all_edges),
        "baseline_reachable_ordered_pairs": baseline_pairs,
        "budgets": sorted(budgets),
    }
    top = [{"graph": name, "edge": f"{source}->{target}", "score": centrality[(source, target)]} for source, target in ranking[:20]]
    return rows, top, metadata
