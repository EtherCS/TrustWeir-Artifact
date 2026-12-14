"""Graph loading, generation, and topology measurements used by E1--E7."""

from __future__ import annotations

import random
from collections import deque
from pathlib import Path
from typing import Iterable, Mapping

from experiments.common import load_json
from offchain.graph import EdgeState, TrustGraph


def load_observed_graph(path: Path) -> tuple[TrustGraph, dict[int, str], Mapping[str, object]]:
    payload = load_json(path)
    if not isinstance(payload, Mapping):
        raise ValueError("observed graph must be a JSON object")
    raw_vertices = payload.get("vertices", [])
    raw_edges = payload.get("edges", [])
    if not isinstance(raw_vertices, list) or not isinstance(raw_edges, list):
        raise ValueError("observed graph vertices and edges must be arrays")
    addresses = sorted(str(vertex["id"]).lower() for vertex in raw_vertices)
    identifiers = {address: index + 1 for index, address in enumerate(addresses)}
    graph = TrustGraph()
    for edge in raw_edges:
        source = identifiers[str(edge["source"]).lower()]
        target = identifiers[str(edge["target"]).lower()]
        capacity = int(edge["total_value_wei"])
        if source != target and capacity > 0:
            graph.update_edge(source, target, EdgeState(capacity, 0))
    reverse = {identifier: address for address, identifier in identifiers.items()}
    return graph, reverse, payload


def random_strong_graph(node_count: int, out_degree: int, seed: int, *, minimum_capacity: int = 10, maximum_capacity: int = 100) -> TrustGraph:
    if node_count < 2 or out_degree < 1 or minimum_capacity <= 0 or maximum_capacity < minimum_capacity:
        raise ValueError("synthetic graphs require at least two nodes, positive degree/capacity, and an ordered capacity range")
    rng = random.Random(seed)
    graph = TrustGraph()
    edges: set[tuple[int, int]] = set()
    for source in range(1, node_count + 1):
        edges.add((source, source % node_count + 1))
    target_edges = min(node_count * out_degree, node_count * (node_count - 1))
    while len(edges) < target_edges:
        source = rng.randint(1, node_count)
        target = rng.randint(1, node_count)
        if source != target:
            edges.add((source, target))
    for source, target in sorted(edges):
        graph.update_edge(source, target, EdgeState(rng.randint(minimum_capacity, maximum_capacity), 0))
    return graph


def clone_graph(graph: TrustGraph) -> TrustGraph:
    return TrustGraph({(source, target): state for source, target, state in graph.edges()})


def without_edges(graph: TrustGraph, removed: set[tuple[int, int]], *, unit_capacity: bool = False) -> TrustGraph:
    output = TrustGraph()
    for source, target, state in graph.edges():
        if (source, target) in removed:
            continue
        capacity = 1 if unit_capacity else state.available
        output.update_edge(source, target, EdgeState(capacity, state.reserved))
    return output


def weak_components(graph: TrustGraph) -> list[set[int]]:
    adjacency: dict[int, set[int]] = {node: set() for node in graph.nodes()}
    for source, target, _state in graph.edges():
        adjacency[source].add(target)
        adjacency[target].add(source)
    return _components(adjacency)


def strongly_connected_components(graph: TrustGraph) -> list[set[int]]:
    adjacency = {node: [target for target, _state in graph.outgoing(node)] for node in graph.nodes()}
    return _strongly_connected_components(adjacency)


def _strongly_connected_components(adjacency: Mapping[int, list[int]]) -> list[set[int]]:
    reverse: dict[int, list[int]] = {node: [] for node in adjacency}
    for source, targets in adjacency.items():
        for target in targets:
            reverse[target].append(source)
    seen: set[int] = set()
    order: list[int] = []
    for start in adjacency:
        if start in seen:
            continue
        stack: list[tuple[int, bool]] = [(start, False)]
        while stack:
            node, expanded = stack.pop()
            if expanded:
                order.append(node)
                continue
            if node in seen:
                continue
            seen.add(node)
            stack.append((node, True))
            for target in adjacency[node]:
                if target not in seen:
                    stack.append((target, False))
    seen.clear()
    output: list[set[int]] = []
    for start in reversed(order):
        if start in seen:
            continue
        component: set[int] = set()
        queue = [start]
        seen.add(start)
        while queue:
            node = queue.pop()
            component.add(node)
            for target in reverse[node]:
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        output.append(component)
    return sorted(output, key=lambda component: (-len(component), min(component)))


def reachable_pair_count(graph: TrustGraph) -> int:
    """Count ordered pairs of distinct vertices connected by positive available capacity."""
    adjacency = {node: [target for target, _state in graph.outgoing(node, routable_only=True)]
                 for node in graph.nodes()}
    total = 0
    # All members of an SCC can reach each other and therefore the same destinations.
    for component in _strongly_connected_components(adjacency):
        source = next(iter(component))
        seen = {source}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            for target in adjacency.get(node, ()):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        total += len(component) * (len(seen) - 1)
    return total


def edge_betweenness(graph: TrustGraph) -> dict[tuple[int, int], float]:
    """Directed, unweighted Brandes edge betweenness without normalization."""
    nodes = graph.nodes()
    adjacency = {node: tuple(target for target, _state in graph.outgoing(node, routable_only=True)) for node in nodes}
    centrality = {(source, target): 0.0 for source, target, _state in graph.edges()}
    for root in nodes:
        predecessors: dict[int, list[int]] = {node: [] for node in nodes}
        paths = {node: 0.0 for node in nodes}
        paths[root] = 1.0
        distance = {node: -1 for node in nodes}
        distance[root] = 0
        queue = deque([root])
        stack: list[int] = []
        while queue:
            source = queue.popleft()
            stack.append(source)
            for target in adjacency[source]:
                if distance[target] < 0:
                    distance[target] = distance[source] + 1
                    queue.append(target)
                if distance[target] == distance[source] + 1:
                    paths[target] += paths[source]
                    predecessors[target].append(source)
        dependency = {node: 0.0 for node in nodes}
        while stack:
            target = stack.pop()
            if paths[target] == 0:
                continue
            for source in predecessors[target]:
                contribution = paths[source] / paths[target] * (1.0 + dependency[target])
                centrality[(source, target)] += contribution
                dependency[source] += contribution
    return centrality


def _components(adjacency: Mapping[int, Iterable[int]]) -> list[set[int]]:
    seen: set[int] = set()
    output: list[set[int]] = []
    for start in sorted(adjacency):
        if start in seen:
            continue
        component = {start}
        seen.add(start)
        queue = [start]
        while queue:
            node = queue.pop()
            for target in adjacency[node]:
                if target not in seen:
                    seen.add(target)
                    component.add(target)
                    queue.append(target)
        output.append(component)
    return sorted(output, key=lambda component: (-len(component), min(component)))
