"""E7: simulate serialized admission of routes computed from stale graph snapshots."""

from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass
from typing import Mapping

from experiments.common import ExperimentResult, ratio
from experiments.graphs import clone_graph, random_strong_graph
from offchain.graph import EdgeState, TrustGraph
from offchain.pathfinder import RouteResult, bounded_capacity_scaling_route


@dataclass(slots=True)
class Reservation:
    release_block: int
    loads: dict[tuple[int, int], int]


def run(config: Mapping[str, object], seed: int = 2027) -> ExperimentResult:
    offered_loads = [int(value) for value in config.get("offered_loads", [4, 8, 16])]
    indexer_lags = [int(value) for value in config.get("indexer_lags", [0, 1, 2])]
    blocks = int(config.get("blocks", 8))
    groups = int(config.get("groups", 4))
    branches = int(config.get("parallel_paths", 4))
    capacity = int(config.get("path_capacity", 10))
    feedback_delay = int(config.get("feedback_delay_blocks", 2))
    max_hops = int(config.get("max_hops", 2))
    max_paths = int(config.get("max_paths", 1))
    synthetic_sizes = [int(value) for value in config.get("synthetic_sizes", [])]
    out_degree = int(config.get("out_degree", 4))
    minimum_capacity = int(config.get("synthetic_capacity_min", 10))
    maximum_capacity = int(config.get("synthetic_capacity_max", 100))
    raw_values = config.get("transaction_values")
    if raw_values is None:
        transaction_values = [int(config.get("transaction_value", capacity))]
    elif isinstance(raw_values, list):
        transaction_values = [int(value) for value in raw_values]
    else:
        raise ValueError("transaction_values must be an array")
    contention_value = int(config.get("contention_transaction_value", transaction_values[0]))
    value_sweep_offered = int(config.get("value_sweep_offered_load", max(offered_loads)))
    value_sweep_lag = int(config.get("value_sweep_indexer_lag", max(indexer_lags)))
    progress = bool(config.get("progress", False))
    progress_interval_blocks = int(config.get("progress_interval_blocks", max(1, blocks // 10)))
    if not offered_loads or not indexer_lags or not transaction_values or any(value <= 0 for value in (*offered_loads, *transaction_values, contention_value, value_sweep_offered, blocks, groups, branches, capacity, feedback_delay, max_hops, max_paths)) or any(value < 0 for value in (*indexer_lags, value_sweep_lag)):
        raise ValueError("E7 loads, values, graph parameters, and route bounds must be positive; indexer lags may be zero")
    if progress_interval_blocks <= 0:
        raise ValueError("E7 progress_interval_blocks must be positive")
    selection_amount = min([contention_value, *transaction_values])
    workloads: list[tuple[str, TrustGraph, list[tuple[int, int]]]] = []
    parallel_graph, parallel_endpoints = _parallel_graph(groups, branches, capacity)
    workloads.append(("parallel", parallel_graph, parallel_endpoints))
    for index, size in enumerate(synthetic_sizes):
        graph = random_strong_graph(size, out_degree, seed + index + 1, minimum_capacity=minimum_capacity, maximum_capacity=maximum_capacity)
        endpoints = _synthetic_endpoints(graph, groups, selection_amount, max_hops, max_paths, seed + index * 1009 + 17)
        workloads.append((f"synthetic-{size}", graph, endpoints))
    rows: list[dict[str, object]] = []
    scenarios_per_graph_pattern = len(offered_loads) * len(indexer_lags) * 2
    if len(transaction_values) > 1:
        scenarios_per_graph_pattern += len(transaction_values) * 2
    total_scenarios = len(workloads) * 2 * scenarios_per_graph_pattern
    completed_scenarios = 0
    if progress:
        print(f"[E7 seed={seed}] start: {len(workloads)} graphs, {total_scenarios} scenarios, {blocks} blocks/scenario", flush=True)

    def execute_scenario(graph_name: str, graph: TrustGraph, endpoints: list[tuple[int, int]], pattern: str, sweep: str, offered: int, lag: int, retry: bool, amount: int) -> None:
        nonlocal completed_scenarios
        completed_scenarios += 1
        label = f"seed={seed} scenario={completed_scenarios}/{total_scenarios} graph={graph_name} pattern={pattern} sweep={sweep} load={offered} lag={lag} policy={'retry' if retry else 'single'} value={amount}"
        if progress:
            print(f"[E7 {label}] start", flush=True)
        started = time.perf_counter()
        row = _scenario(sweep, graph_name, graph, endpoints, pattern, offered, lag, retry, amount, max_hops, max_paths, blocks, feedback_delay, progress=progress, progress_interval_blocks=progress_interval_blocks, progress_label=label)
        rows.append(row)
        if progress:
            elapsed = time.perf_counter() - started
            print(f"[E7 {label}] complete: admission={float(row['admission_rate']):.4f}, elapsed={elapsed:.1f}s", flush=True)

    for graph_index, (graph_name, graph, endpoints) in enumerate(workloads, start=1):
        for pattern in ("uniform", "hotspot"):
            if progress:
                print(f"[E7 seed={seed}] graph {graph_index}/{len(workloads)}={graph_name}, pattern={pattern}", flush=True)
            for offered in offered_loads:
                for lag in indexer_lags:
                    for retry in (False, True):
                        execute_scenario(graph_name, graph, endpoints, pattern, "contention", offered, lag, retry, contention_value)
            if len(transaction_values) > 1:
                for amount in transaction_values:
                    for retry in (False, True):
                        execute_scenario(graph_name, graph, endpoints, pattern, "transaction-value", value_sweep_offered, value_sweep_lag, retry, amount)
    if progress:
        print(f"[E7 seed={seed}] complete: {completed_scenarios}/{total_scenarios} scenarios", flush=True)
    summary = {
        "measurements": len(rows),
        "graphs": [{"graph": name, "vertices": len(graph.nodes()), "edges": len(graph), "endpoint_groups": len(endpoints)} for name, graph, endpoints in workloads],
        "transaction_values": transaction_values,
        "contention_transaction_value": contention_value,
        "max_hops": max_hops,
        "max_paths": max_paths,
        "maximum_stale_revert_rate": max((float(row["stale_revert_rate"]) for row in rows), default=0.0),
        "maximum_retry_admission_gain": _maximum_retry_gain(rows),
        "note": "The contention sweep varies offered load at one configured transaction value; the transaction-value sweep fixes offered load and indexer lag. Both run on the controlled parallel graph and seeded synthetic graphs. Clients in one block share an indexed snapshot, while contract admissions are serialized.",
    }
    return ExperimentResult({"rows": rows}, summary)


def _routing_subgraph(base: TrustGraph, pairs: list[tuple[int, int]], hops: int) -> TrustGraph:
    """Keep every edge on a possible hop-bounded route, regardless of capacity.

    Removing edges outside this superset cannot change the first feasible BFS
    path, even as reservations change. It can only skip empty scaling rounds.
    This pruning is for the E7 simulation only. E2 times the full graph.
    """
    forward: dict[int, list[int]] = {}
    reverse: dict[int, list[int]] = {}
    for u, v, _ in base.edges():
        forward.setdefault(u, []).append(v)
        reverse.setdefault(v, []).append(u)

    def distances(start: int, adjacency: dict[int, list[int]]) -> dict[int, int]:
        distance = {start: 0}
        queue = deque([start])
        while queue:
            u = queue.popleft()
            if distance[u] >= hops - 1:
                continue
            for v in adjacency.get(u, ()):
                if v not in distance:
                    distance[v] = distance[u] + 1
                    queue.append(v)
        return distance

    result = TrustGraph()
    for source, target in pairs:
        remaining = distances(target, reverse)
        for u, depth in distances(source, forward).items():
            for v in forward.get(u, ()):
                if depth + 1 + remaining.get(v, hops) <= hops:
                    result.update_edge(u, v, base.require_edge(u, v))
    return result


def _scenario(sweep: str, graph_name: str, base_graph: TrustGraph, endpoints: list[tuple[int, int]], pattern: str, offered: int, lag: int, retry: bool, amount: int, max_hops: int, max_paths: int, blocks: int, feedback_delay: int, *, progress: bool = False, progress_interval_blocks: int = 1, progress_label: str = "") -> dict[str, object]:
    graph = _routing_subgraph(base_graph, endpoints[:1] if pattern == "hotspot" else endpoints, max_hops)
    history: deque[TrustGraph] = deque(maxlen=lag)
    reservations: list[Reservation] = []
    attempted = admitted = stale_reverts = retries = admitted_value = 0
    completion_attempts: list[int] = []
    for block in range(blocks):
        active: list[Reservation] = []
        for reservation in reservations:
            if reservation.release_block <= block:
                _release(graph, reservation.loads)
            else:
                active.append(reservation)
        reservations = active
        # At startup, a lag beyond the available history sees the oldest snapshot.
        visible = history[0] if history else clone_graph(graph)
        # Amount and bounds are fixed for this scenario. Only route discovery is
        # shared. Every request still competes for capacity on the live graph.
        initial_routes: dict[tuple[int, int], RouteResult] = {}
        failed_refreshes: set[tuple[int, int]] = set()
        single_paths: dict[tuple[int, int], tuple[RouteResult, int]] = {}
        for request in range(offered):
            attempted += 1
            group = 0 if pattern == "hotspot" else (block * offered + request) % len(endpoints)
            pair = endpoints[group]
            if pair not in initial_routes:
                initial_routes[pair] = bounded_capacity_scaling_route(visible, *pair, amount, max_hops=max_hops, max_paths=max_paths)
            route = initial_routes[pair]
            submission_count = 0
            success = False
            if route.complete:
                submission_count += 1
                success = _admit(graph, route)
                if not success:
                    stale_reverts += 1
            if retry and not success and pair not in failed_refreshes:
                refreshed = _refresh_route(graph, pair, amount, max_hops, max_paths, single_paths)
                if refreshed.complete:
                    retries += 1
                    submission_count += 1
                    success = _admit(graph, refreshed)
                    route = refreshed
                else:
                    failed_refreshes.add(pair)
            if success:
                # A reservation changes the graph used by every live refresh.
                failed_refreshes.clear()
                admitted += 1
                admitted_value += amount
                completion_attempts.append(submission_count)
                reservations.append(Reservation(block + feedback_delay, _route_loads(route)))
        if lag:
            history.append(clone_graph(graph))
        if progress and ((block + 1) % progress_interval_blocks == 0 or block + 1 == blocks):
            print(f"[E7 {progress_label}] block {block + 1}/{blocks}: attempts={attempted}, admitted={admitted}, admission={ratio(admitted, attempted):.4f}", flush=True)
    return {
        "sweep": sweep,
        "graph": graph_name,
        "vertices": len(base_graph.nodes()),
        "edges": len(base_graph),
        "endpoint_groups": len(endpoints),
        "pattern": pattern,
        "transaction_value": amount,
        "h_max": max_hops,
        "k_max": max_paths,
        "offered_transactions_per_block": offered,
        "indexer_lag_blocks": lag,
        "policy": "refresh-and-retry" if retry else "single-shot",
        "blocks": blocks,
        "attempted": attempted,
        "admitted": admitted,
        "admission_rate": ratio(admitted, attempted),
        "committed_value_per_block": ratio(admitted_value, blocks),
        "stale_route_reverts": stale_reverts,
        "stale_revert_rate": ratio(stale_reverts, attempted),
        "retries": retries,
        "mean_submission_attempts_for_success": ratio(sum(completion_attempts), len(completion_attempts)),
    }


def _refresh_route(
    graph: TrustGraph, pair: tuple[int, int], amount: int, max_hops: int, max_paths: int,
    single_paths: dict[tuple[int, int], tuple[RouteResult, int]],
) -> RouteResult:
    # Within one block, capacities only decrease. No earlier BFS path or higher
    # scaling threshold can become feasible. A single path remains the first
    # choice while it meets its original threshold and carries the full amount.
    def bottleneck(route: RouteResult) -> int:
        nodes = route.paths[0].nodes
        return min(graph.require_edge(u, v).available for u, v in zip(nodes, nodes[1:]))

    if pair in single_paths:
        route, required = single_paths[pair]
        if bottleneck(route) >= required:
            return route
        del single_paths[pair]
    route = bounded_capacity_scaling_route(graph, *pair, amount, max_hops=max_hops, max_paths=max_paths)
    if route.complete and len(route.paths) == 1:
        # The search tries powers of two from high to low, so the first
        # successful threshold is the highest power of two at most this bottleneck.
        threshold = 1 << (bottleneck(route).bit_length() - 1)
        single_paths[pair] = (route, max(threshold, amount))
    return route


def _synthetic_endpoints(graph: TrustGraph, count: int, amount: int, max_hops: int, max_paths: int, seed: int) -> list[tuple[int, int]]:
    nodes = graph.nodes()
    rng = random.Random(seed)
    endpoints: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    attempts = 0
    limit = max(1_000, count * 200)
    while len(endpoints) < count and attempts < limit:
        source, target = rng.sample(nodes, 2)
        attempts += 1
        if (source, target) in seen:
            continue
        seen.add((source, target))
        route = bounded_capacity_scaling_route(graph, source, target, amount, max_hops=max_hops, max_paths=max_paths)
        if route.complete:
            endpoints.append((source, target))
    if not endpoints:
        raise ValueError("no synthetic endpoint pair can carry the smallest configured transaction value within H_max/K_max")
    return endpoints


def _parallel_graph(groups: int, branches: int, capacity: int) -> tuple[TrustGraph, list[tuple[int, int]]]:
    graph = TrustGraph()
    endpoints: list[tuple[int, int]] = []
    next_node = 1
    for _group in range(groups):
        source = next_node
        target = source + 1
        next_node += 2
        endpoints.append((source, target))
        for _branch in range(branches):
            middle = next_node
            next_node += 1
            graph.update_edge(source, middle, EdgeState(capacity, 0))
            graph.update_edge(middle, target, EdgeState(capacity, 0))
    return graph, endpoints


def _route_loads(route: RouteResult) -> dict[tuple[int, int], int]:
    loads: dict[tuple[int, int], int] = {}
    for path in route.paths:
        for edge in zip(path.nodes, path.nodes[1:]):
            loads[edge] = loads.get(edge, 0) + path.amount
    return loads


def _admit(graph: TrustGraph, route: RouteResult) -> bool:
    loads = _route_loads(route)
    if any(graph.edge(source, target) is None or graph.require_edge(source, target).available < amount for (source, target), amount in loads.items()):
        return False
    for (source, target), amount in loads.items():
        state = graph.require_edge(source, target)
        graph.update_edge(source, target, EdgeState(state.available - amount, state.reserved + amount))
    return True


def _release(graph: TrustGraph, loads: Mapping[tuple[int, int], int]) -> None:
    for (source, target), amount in loads.items():
        state = graph.require_edge(source, target)
        graph.update_edge(source, target, EdgeState(state.available + amount, state.reserved - amount))


def _maximum_retry_gain(rows: list[dict[str, object]]) -> float:
    grouped: dict[tuple[str, str, str, int, int, int], dict[str, float]] = {}
    for row in rows:
        key = (str(row["sweep"]), str(row["graph"]), str(row["pattern"]), int(row["offered_transactions_per_block"]), int(row["indexer_lag_blocks"]), int(row["transaction_value"]))
        grouped.setdefault(key, {})[str(row["policy"])] = float(row["admission_rate"])
    return max((values.get("refresh-and-retry", 0.0) - values.get("single-shot", 0.0) for values in grouped.values()), default=0.0)
