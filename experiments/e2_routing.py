"""E2: bounded-routing utility and pathfinder scalability."""

from __future__ import annotations

import random
import time
from collections import deque
from pathlib import Path
from typing import Mapping

from experiments.common import ExperimentResult, distribution, percentile, ratio
from experiments.graphs import load_observed_graph, random_strong_graph
from offchain.graph import TrustGraph
from offchain.pathfinder import bounded_capacity_scaling_route, bounded_unscaled_bfs_route, bounded_widest_route, encode_canonical_witness, single_path_route, unrestricted_max_flow


ROUTING_ALGORITHMS = {
    "capacity-scaling": bounded_capacity_scaling_route,
    "unscaled-bfs": bounded_unscaled_bfs_route,
    "repeated-widest": bounded_widest_route,
}


def run(graph_path: Path, config: Mapping[str, object], seed: int) -> ExperimentResult:
    query_count = int(config.get("queries", 20))
    hop_limits = [int(value) for value in config.get("h_max", [2, 3, 4])]
    path_limits = [int(value) for value in config.get("k_max", [1, 2, 4])]
    out_degree = int(config.get("out_degree", 4))
    synthetic_sizes = [int(value) for value in config.get("synthetic_sizes", [64, 256])]
    synthetic_amount = int(config.get("synthetic_query_amount", 50))
    algorithm_names = _configured_algorithms(config)
    utility_algorithm = str(config.get("utility_algorithm", "capacity-scaling"))
    if query_count <= 0 or out_degree <= 0 or synthetic_amount <= 0 or any(value < 2 for value in synthetic_sizes) or not hop_limits or not path_limits or any(value <= 0 for value in (*hop_limits, *path_limits)):
        raise ValueError("queries, graph parameters, h_max, and k_max must be positive")
    ordered_hop_limits = sorted(set(hop_limits))
    ordered_path_limits = sorted(set(path_limits))
    comparison_h_max = ordered_hop_limits[len(ordered_hop_limits) // 2]
    comparison_k_max = ordered_path_limits[len(ordered_path_limits) // 2]
    maximum_h_max = max(ordered_hop_limits)
    maximum_k_max = max(ordered_path_limits)
    observed_algorithm_k_max = config.get("observed_algorithm_k_max")
    if observed_algorithm_k_max is not None:
        observed_algorithm_k_max = int(observed_algorithm_k_max)
        if observed_algorithm_k_max not in ordered_path_limits:
            raise ValueError("observed_algorithm_k_max must be included in k_max")
    if utility_algorithm not in algorithm_names:
        raise ValueError("utility_algorithm must be included in pathfinder_algorithms")
    observed, _addresses, _payload = load_observed_graph(graph_path)
    graphs: list[tuple[str, TrustGraph, int]] = [("observed", observed, _median_capacity(observed))]
    for index, size in enumerate(synthetic_sizes):
        graphs.append((f"synthetic-{size}", random_strong_graph(size, out_degree, seed + index + 1), synthetic_amount))

    rows: list[dict[str, object]] = []
    graph_metadata: list[dict[str, object]] = []
    for graph_index, (name, graph, amount) in enumerate(graphs):
        queries, eligible_pairs = _queries(
            graph, query_count, seed + graph_index * 1009, amount, synthetic=name != "observed"
        )
        possible_pairs = len(graph.nodes()) * max(0, len(graph.nodes()) - 1)
        topology_feasible_queries = sum(unrestricted_flow >= value for _source, _target, value, unrestricted_flow in queries)
        graph_metadata.append({"graph": name, "vertices": len(graph.nodes()), "edges": len(graph), "request_value_cap": amount, "request_value_policy": "min(cap, source_max_available_outgoing_capacity)", "eligible_reachable_ordered_pairs": eligible_pairs, "reachable_ordered_pair_fraction": ratio(eligible_pairs, possible_pairs), "sampled_topology_feasible_queries": topology_feasible_queries, "sampled_topology_feasibility_rate": ratio(topology_feasible_queries, len(queries))})
        for max_hops in hop_limits:
            for max_paths in path_limits:
                is_algorithm_comparison = (max_hops, max_paths) in {(maximum_h_max, maximum_k_max), (comparison_h_max, comparison_k_max)} or (name == "observed" and observed_algorithm_k_max == max_paths)
                algorithms = algorithm_names if is_algorithm_comparison else (utility_algorithm,)
                for query_index, (source, target, value, unrestricted_flow) in enumerate(queries):
                    topology_feasible = unrestricted_flow >= value
                    single = single_path_route(graph, source, target, value, max_hops=max_hops)
                    for algorithm in algorithms:
                        started = time.perf_counter_ns()
                        route = ROUTING_ALGORITHMS[algorithm](graph, source, target, value, max_hops=max_hops, max_paths=max_paths)
                        latency_us = (time.perf_counter_ns() - started) / 1_000
                        if route.complete and not topology_feasible:
                            raise RuntimeError("a bounded route cannot admit a topology-infeasible request")
                        witness_bytes = 0
                        if route.paths:
                            witness_bytes = len(encode_canonical_witness(route.paths).cast_argument().encode("utf-8"))
                        rows.append(
                            {
                                "graph": name,
                                "vertices": len(graph.nodes()),
                                "edges": len(graph),
                                "algorithm": algorithm,
                                "query": query_index,
                                "source": source,
                                "target": target,
                                "amount": value,
                                "h_max": max_hops,
                                "k_max": max_paths,
                                "routed": route.routed,
                                "request_value": value,
                                "unrestricted_flow": unrestricted_flow,
                                "topology_feasible": topology_feasible,
                                "attainable_flow_ratio": ratio(route.routed, value),
                                "admitted": route.complete,
                                "single_path_admitted": single.complete,
                                "path_count": len(route.paths),
                                "edge_occurrences": sum(len(path.nodes) - 1 for path in route.paths),
                                "max_path_hops": max((len(path.nodes) - 1 for path in route.paths), default=0),
                                "witness_text_bytes": witness_bytes,
                                "latency_us": latency_us,
                            }
                        )
    aggregates = _aggregate(rows)
    summary = {
        "graphs": graph_metadata,
        "query_count_per_graph": query_count,
        "measurements": len(rows),
        "utility_algorithm": utility_algorithm,
        "pathfinder_algorithms": list(algorithm_names),
        "algorithm_comparison_h_max": comparison_h_max,
        "algorithm_comparison_k_max": comparison_k_max,
        "algorithm_max_h_max": maximum_h_max,
        "algorithm_max_k_max": maximum_k_max,
        "observed_algorithm_k_max": observed_algorithm_k_max,
        "routing_latency_us": distribution(float(row["latency_us"]) for row in rows),
        "best_observed_admission_rate": max((float(row["admission_rate"]) for row in aggregates if row["graph"] == "observed" and row["algorithm"] == utility_algorithm), default=0.0),
        "best_observed_topology_feasible_admission_rate": max((float(row["topology_feasible_admission_rate"]) for row in aggregates if row["graph"] == "observed" and row["algorithm"] == utility_algorithm), default=0.0),
        "note": "Routing requests are sampled from ordered source-destination pairs reachable through positive available capacity. For each source, the request value is min(cap, the source's largest outgoing available edge), where cap is the configured graph-level value. Unrestricted maximum flow is computed only after request generation to classify whether the fixed request value is topology-feasible. Results report both overall admission and admission conditioned on topology-feasible requests. The primary capacity-scaling algorithm is swept over every H_max/K_max pair; configured baselines run at the maximum and middle bounds to compare algorithm behavior under both route budgets. When observed_algorithm_k_max is configured, all pathfinders also run on the Ethereum-derived graph at that common path budget across every H_max.",
    }
    return ExperimentResult({"rows": rows, "aggregates": aggregates}, summary)


def _queries(graph: TrustGraph, count: int, seed: int, amount: int, *, synthetic: bool = False) -> tuple[list[tuple[int, int, int, int]], int]:
    nodes = graph.nodes()
    if len(nodes) < 2:
        return [], 0
    # random_strong_graph contains a positive directed ring. All n(n-1)
    # ordered pairs are reachable. Index that same sorted sequence lazily
    # to avoid materializing 67,100,672 tuples for the paper's largest graph.
    pairs = None if synthetic else _reachable_pairs(graph)
    pair_count = len(nodes) * (len(nodes) - 1) if pairs is None else len(pairs)
    if not pair_count:
        return [], 0
    rng = random.Random(seed)
    output: list[tuple[int, int, int, int]] = []
    for _index in range(count):
        index = rng.randrange(pair_count)
        if pairs is None:
            i, j = divmod(index, len(nodes) - 1)
            source, target = nodes[i], nodes[j + (j >= i)]
        else:
            source, target = pairs[index]
        source_capacity = max((state.available for _target, state in graph.outgoing(source, routable_only=True)), default=0)
        request_value = min(amount, source_capacity)
        if request_value > 0:
            output.append((source, target, request_value, unrestricted_max_flow(graph, source, target)))
    return output, pair_count


def _reachable_pairs(graph: TrustGraph) -> list[tuple[int, int]]:
    adjacency = {node: tuple(target for target, _state in graph.outgoing(node, routable_only=True)) for node in graph.nodes()}
    pairs: list[tuple[int, int]] = []
    for source in graph.nodes():
        seen = {source}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            for target in adjacency[node]:
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        pairs.extend((source, target) for target in sorted(seen - {source}))
    return pairs


def _median_capacity(graph: TrustGraph) -> int:
    capacities = [state.available for _source, _target, state in graph.edges() if state.available > 0]
    return max(1, int(percentile(capacities, 0.5)))


def _configured_algorithms(config: Mapping[str, object]) -> tuple[str, ...]:
    raw = config.get("pathfinder_algorithms", list(ROUTING_ALGORITHMS))
    if not isinstance(raw, list) or not raw:
        raise ValueError("pathfinder_algorithms must be a nonempty array")
    names = tuple(dict.fromkeys(str(value) for value in raw))
    unknown = sorted(set(names) - set(ROUTING_ALGORITHMS))
    if unknown:
        raise ValueError(f"unknown pathfinder algorithms: {', '.join(unknown)}")
    return names


def _aggregate(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[str, str, int, int], list[dict[str, object]]] = {}
    for row in rows:
        groups.setdefault((str(row["graph"]), str(row["algorithm"]), int(row["h_max"]), int(row["k_max"])), []).append(row)
    output: list[dict[str, object]] = []
    for (graph, algorithm, max_hops, max_paths), values in sorted(groups.items()):
        topology_feasible = [value for value in values if bool(value["topology_feasible"])]
        admitted = sum(bool(value["admitted"]) for value in values)
        feasible_admitted = sum(bool(value["admitted"]) for value in topology_feasible)
        output.append(
            {
                "graph": graph,
                "algorithm": algorithm,
                "h_max": max_hops,
                "k_max": max_paths,
                "attempts": len(values),
                "admission_rate": admitted / len(values),
                "topology_feasibility_rate": len(topology_feasible) / len(values),
                "topology_infeasible_rate": (len(values) - len(topology_feasible)) / len(values),
                "topology_feasible_rejection_rate": (len(topology_feasible) - feasible_admitted) / len(values),
                "topology_feasible_admission_rate": ratio(feasible_admitted, len(topology_feasible)),
                "single_path_admission_rate": sum(bool(value["single_path_admitted"]) for value in values) / len(values),
                "mean_attainable_flow_ratio": sum(float(value["attainable_flow_ratio"]) for value in values) / len(values),
                "p50_latency_us": percentile((float(value["latency_us"]) for value in values), 0.50),
                "p95_latency_us": percentile((float(value["latency_us"]) for value in values), 0.95),
                "p99_latency_us": percentile((float(value["latency_us"]) for value in values), 0.99),
                "mean_path_count": sum(int(value["path_count"]) for value in values) / len(values),
                "mean_edge_occurrences": sum(int(value["edge_occurrences"]) for value in values) / len(values),
                "mean_witness_text_bytes": sum(int(value["witness_text_bytes"]) for value in values) / len(values),
            }
        )
    return output
