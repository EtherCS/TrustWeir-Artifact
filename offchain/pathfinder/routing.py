"""Bounded routing algorithms and TrustWeir route-witness construction."""

from __future__ import annotations

import heapq
import itertools
from collections import deque
from dataclasses import asdict, dataclass
from typing import Iterable, Iterator, Sequence

from offchain.graph import TrustGraph


class RouteValidationError(ValueError):
    pass


class ExactOracleLimit(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RoutePath:
    nodes: tuple[int, ...]
    amount: int

    def to_dict(self) -> dict[str, object]:
        return {"nodes": list(self.nodes), "amount": self.amount}


@dataclass(frozen=True, slots=True)
class CanonicalEdgeLoad:
    from_agent: int
    to_agent: int
    amount: int

    def to_dict(self) -> dict[str, int]:
        return {
            "fromAgent": self.from_agent,
            "toAgent": self.to_agent,
            "amount": self.amount,
        }


@dataclass(frozen=True, slots=True)
class RouteWitness:
    edge_loads: tuple[CanonicalEdgeLoad, ...]
    edge_indices: tuple[int, ...]
    node_order: tuple[int, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "edgeLoads": [load.to_dict() for load in self.edge_loads],
            "edgeIndices": list(self.edge_indices),
            "nodeOrder": list(self.node_order),
        }

    def cast_argument(self) -> str:
        loads = ",".join(
            f"({load.from_agent},{load.to_agent},{load.amount})" for load in self.edge_loads
        )
        indices = ",".join(str(value) for value in self.edge_indices)
        node_order = ",".join(str(value) for value in self.node_order)
        return f"([{loads}],[{indices}],[{node_order}])"

    def packed_cast_argument(self) -> str:
        if any(value < 0 or value > 0xFFFF for value in (*self.edge_indices, *self.node_order)):
            raise RouteValidationError("packed witness indices must fit in uint16")
        loads = ",".join(
            f"({load.from_agent},{load.to_agent},{load.amount})" for load in self.edge_loads
        )
        indices = b"".join(value.to_bytes(2, "big") for value in self.edge_indices)
        node_order = b"".join(value.to_bytes(2, "big") for value in self.node_order)
        return f"([{loads}],0x{indices.hex()},0x{node_order.hex()})"

    def load_witness_bytes(self) -> bytes:
        return encode_edge_load_witness(self.edge_loads)


@dataclass(frozen=True, slots=True)
class RouteResult:
    paths: tuple[RoutePath, ...]
    requested: int
    routed: int

    @property
    def complete(self) -> bool:
        return self.routed == self.requested

    def to_dict(self) -> dict[str, object]:
        return {
            "paths": [path.to_dict() for path in self.paths],
            "requested": self.requested,
            "routed": self.routed,
            "complete": self.complete,
        }


@dataclass(frozen=True, slots=True)
class QueryEvaluation:
    source: int
    target: int
    amount: int
    heuristic_flow: int
    exact_flow: int
    unrestricted_flow: int
    widest_flow: int
    false_negative: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def encode_canonical_witness(paths: Sequence[RoutePath]) -> RouteWitness:
    if not paths:
        raise RouteValidationError("route has no paths")
    aggregate: dict[tuple[int, int], int] = {}
    for path in paths:
        if path.amount <= 0 or len(path.nodes) < 2:
            raise RouteValidationError("paths require positive value and at least one edge")
        if len(set(path.nodes)) != len(path.nodes):
            raise RouteValidationError("path is not simple")
        for edge in zip(path.nodes, path.nodes[1:]):
            aggregate[edge] = aggregate.get(edge, 0) + path.amount
    ordered_edges = sorted(aggregate)
    edge_lookup = {edge: index for index, edge in enumerate(ordered_edges)}
    edge_loads = tuple(
        CanonicalEdgeLoad(source, target, aggregate[(source, target)])
        for source, target in ordered_edges
    )
    edge_indices = tuple(
        edge_lookup[edge]
        for path in paths
        for edge in zip(path.nodes, path.nodes[1:])
    )
    node_order = tuple(
        position
        for path in paths
        for position in sorted(range(len(path.nodes)), key=path.nodes.__getitem__)
    )
    return RouteWitness(edge_loads, edge_indices, node_order)


def encode_edge_load_witness(edge_loads: Sequence[CanonicalEdgeLoad]) -> bytes:
    """Encode the committed route-load witness used by feedback and timeout resolution."""
    if not 1 <= len(edge_loads) <= 0xFFFF:
        raise RouteValidationError("edge-load witness count must fit in uint16")
    encoded = bytearray(len(edge_loads).to_bytes(2, "big"))
    previous: tuple[int, int] | None = None
    for load in edge_loads:
        edge = (load.from_agent, load.to_agent)
        if previous is not None and edge <= previous:
            raise RouteValidationError("edge-load witness must be strictly canonical")
        _require_uint(load.from_agent, 64, "from-agent ID")
        _require_uint(load.to_agent, 64, "to-agent ID")
        _require_uint(load.amount, 128, "edge load", positive=True)
        encoded.extend(load.from_agent.to_bytes(8, "big"))
        encoded.extend(load.to_agent.to_bytes(8, "big"))
        encoded.extend(load.amount.to_bytes(16, "big"))
        previous = edge
    return bytes(encoded)


def encode_compact_route(
    sender_agent: int,
    receiver_agent: int,
    amount: int,
    paths: Sequence[RoutePath],
    witness: RouteWitness,
) -> bytes:
    """Encode the complete bounded route consumed by the compact contract entry point."""
    _require_uint(sender_agent, 64, "sender-agent ID")
    _require_uint(receiver_agent, 64, "receiver-agent ID")
    _require_uint(amount, 128, "transaction amount", positive=True)
    if sender_agent == receiver_agent:
        raise RouteValidationError("sender and receiver must differ")
    if not 1 <= len(paths) <= 0xFFFF:
        raise RouteValidationError("path count must fit in uint16")
    if sum(path.amount for path in paths) != amount:
        raise RouteValidationError("path values do not equal transaction value")

    encoded = bytearray((1,))
    encoded.extend(sender_agent.to_bytes(8, "big"))
    encoded.extend(receiver_agent.to_bytes(8, "big"))
    encoded.extend(amount.to_bytes(16, "big"))
    encoded.extend(len(paths).to_bytes(2, "big"))
    total_segments = 0
    total_nodes = 0
    for path in paths:
        if not 2 <= len(path.nodes) <= 0xFFFF:
            raise RouteValidationError("compact path node count must fit in uint16")
        _require_uint(path.amount, 128, "path amount", positive=True)
        if path.nodes[0] != sender_agent or path.nodes[-1] != receiver_agent:
            raise RouteValidationError("invalid compact path endpoints")
        encoded.extend(len(path.nodes).to_bytes(2, "big"))
        encoded.extend(path.amount.to_bytes(16, "big"))
        for node in path.nodes:
            _require_uint(node, 64, "path node")
            encoded.extend(node.to_bytes(8, "big"))
        total_segments += len(path.nodes) - 1
        total_nodes += len(path.nodes)

    if len(witness.edge_indices) != total_segments or len(witness.node_order) != total_nodes:
        raise RouteValidationError("invalid compact witness shape")
    encoded.extend(encode_edge_load_witness(witness.edge_loads))
    for value in (*witness.edge_indices, *witness.node_order):
        _require_uint(value, 16, "compact witness index")
        encoded.extend(value.to_bytes(2, "big"))
    return bytes(encoded)


def _require_uint(value: int, bits: int, label: str, *, positive: bool = False) -> None:
    lower = 1 if positive else 0
    if not lower <= value < 1 << bits:
        qualifier = "positive " if positive else ""
        raise RouteValidationError(f"{label} must be a {qualifier}uint{bits}")


def validate_route(
    graph: TrustGraph,
    source: int,
    target: int,
    amount: int,
    paths: Sequence[RoutePath],
    witness: RouteWitness,
    *,
    max_hops: int,
    max_paths: int,
) -> None:
    if source == target or amount <= 0:
        raise RouteValidationError("invalid endpoints or amount")
    if not 1 <= len(paths) <= max_paths:
        raise RouteValidationError("invalid path count")
    total_segments = 0
    total_nodes = 0
    submitted = 0
    for path in paths:
        hops = len(path.nodes) - 1
        if not 1 <= hops <= max_hops:
            raise RouteValidationError("invalid path length")
        if path.nodes[0] != source or path.nodes[-1] != target:
            raise RouteValidationError("invalid path endpoints")
        if path.amount <= 0:
            raise RouteValidationError("invalid path amount")
        submitted += path.amount
        total_segments += hops
        total_nodes += len(path.nodes)
    if submitted != amount:
        raise RouteValidationError("path values do not equal transaction value")
    if not 1 <= len(witness.edge_loads) <= total_segments:
        raise RouteValidationError("invalid edge table size")
    if len(witness.edge_indices) != total_segments or len(witness.node_order) != total_nodes:
        raise RouteValidationError("invalid witness shape")

    table_edges = tuple((load.from_agent, load.to_agent) for load in witness.edge_loads)
    if table_edges != tuple(sorted(set(table_edges))):
        raise RouteValidationError("edge table is not strictly sorted and unique")
    if any(load.amount <= 0 for load in witness.edge_loads):
        raise RouteValidationError("edge table contains a nonpositive load")

    computed = [0] * len(witness.edge_loads)
    edge_cursor = 0
    node_cursor = 0
    for path in paths:
        local_order = witness.node_order[node_cursor : node_cursor + len(path.nodes)]
        node_cursor += len(path.nodes)
        if sorted(local_order) != list(range(len(path.nodes))):
            raise RouteValidationError("node-order certificate is not a permutation")
        sorted_nodes = [path.nodes[position] for position in local_order]
        if any(left >= right for left, right in zip(sorted_nodes, sorted_nodes[1:])):
            raise RouteValidationError("path is not simple or node-order certificate is invalid")
        for source_node, target_node in zip(path.nodes, path.nodes[1:]):
            edge_index = witness.edge_indices[edge_cursor]
            edge_cursor += 1
            if not 0 <= edge_index < len(witness.edge_loads):
                raise RouteValidationError("edge index is out of range")
            load = witness.edge_loads[edge_index]
            if (load.from_agent, load.to_agent) != (source_node, target_node):
                raise RouteValidationError("edge index does not match path occurrence")
            computed[edge_index] += path.amount
    for index, load in enumerate(witness.edge_loads):
        if computed[index] != load.amount:
            raise RouteValidationError("claimed aggregate load is incorrect")
        state = graph.edge(load.from_agent, load.to_agent)
        if state is None:
            raise RouteValidationError("route contains a missing edge")
        if state.available < load.amount:
            raise RouteValidationError("route exceeds available capacity")


def bounded_capacity_scaling_route(
    graph: TrustGraph,
    source: int,
    target: int,
    amount: int,
    *,
    max_hops: int,
    max_paths: int,
) -> RouteResult:
    if amount <= 0 or max_hops <= 0 or max_paths <= 0:
        raise ValueError("amount and route bounds must be positive")
    residual = graph.available_capacities()
    maximum = max(residual.values(), default=0)
    threshold = 1 << (maximum.bit_length() - 1) if maximum else 0
    paths: list[RoutePath] = []
    routed = 0
    while threshold and routed < amount and len(paths) < max_paths:
        path = _threshold_path(residual, source, target, max_hops, threshold)
        if path is None:
            threshold //= 2
            continue
        bottleneck = min(residual[edge] for edge in zip(path, path[1:]))
        path_amount = min(bottleneck, amount - routed)
        for edge in zip(path, path[1:]):
            residual[edge] -= path_amount
        paths.append(RoutePath(path, path_amount))
        routed += path_amount
    return RouteResult(tuple(paths), amount, routed)


def bounded_unscaled_bfs_route(
    graph: TrustGraph,
    source: int,
    target: int,
    amount: int,
    *,
    max_hops: int,
    max_paths: int,
) -> RouteResult:
    """Repeated hop-bounded BFS without capacity-scaling thresholds."""
    if amount <= 0 or max_hops <= 0 or max_paths <= 0:
        raise ValueError("amount and route bounds must be positive")
    residual = graph.available_capacities()
    paths: list[RoutePath] = []
    routed = 0
    while routed < amount and len(paths) < max_paths:
        path = _threshold_path(residual, source, target, max_hops, 1)
        if path is None:
            break
        bottleneck = min(residual[edge] for edge in zip(path, path[1:]))
        path_amount = min(bottleneck, amount - routed)
        for edge in zip(path, path[1:]):
            residual[edge] -= path_amount
        paths.append(RoutePath(path, path_amount))
        routed += path_amount
    return RouteResult(tuple(paths), amount, routed)


def bounded_widest_route(
    graph: TrustGraph,
    source: int,
    target: int,
    amount: int,
    *,
    max_hops: int,
    max_paths: int,
) -> RouteResult:
    """Repeatedly augment along the widest residual hop-bounded path."""
    if amount <= 0 or max_hops <= 0 or max_paths <= 0:
        raise ValueError("amount and route bounds must be positive")
    residual = graph.available_capacities()
    paths: list[RoutePath] = []
    routed = 0
    while routed < amount and len(paths) < max_paths:
        candidate = _widest_residual_path(residual, source, target, max_hops)
        if candidate is None:
            break
        path, width = candidate
        path_amount = min(width, amount - routed)
        for edge in zip(path, path[1:]):
            residual[edge] -= path_amount
        paths.append(RoutePath(path, path_amount))
        routed += path_amount
    return RouteResult(tuple(paths), amount, routed)


def widest_path(
    graph: TrustGraph, source: int, target: int, *, max_hops: int
) -> tuple[tuple[int, ...], int] | None:
    if max_hops <= 0:
        raise ValueError("max_hops must be positive")
    return _widest_residual_path(graph.available_capacities(), source, target, max_hops)


def _widest_residual_path(
    residual: Mapping[tuple[int, int], int], source: int, target: int, max_hops: int
) -> tuple[tuple[int, ...], int] | None:
    outgoing: dict[int, list[int]] = {}
    for (left, right), capacity in residual.items():
        if capacity > 0:
            outgoing.setdefault(left, []).append(right)
    for neighbors in outgoing.values():
        neighbors.sort()
    heap: list[tuple[int, int, int]] = [(-(1 << 256), 0, source)]
    best: dict[tuple[int, int], int] = {(source, 0): 1 << 256}
    parent: dict[tuple[int, int], tuple[int, int]] = {}
    while heap:
        negative_width, hops, node = heapq.heappop(heap)
        width = -negative_width
        if width != best.get((node, hops)):
            continue
        if node == target and hops > 0:
            path = [node]
            state = (node, hops)
            while state in parent:
                state = parent[state]
                path.append(state[0])
            path.reverse()
            return _remove_cycles(path), width
        if hops == max_hops:
            continue
        for neighbor in outgoing.get(node, ()):
            candidate = min(width, residual[(node, neighbor)])
            key = (neighbor, hops + 1)
            if candidate <= best.get(key, 0):
                continue
            best[key] = candidate
            parent[key] = (node, hops)
            heapq.heappush(heap, (-candidate, hops + 1, neighbor))
    return None


def single_path_route(
    graph: TrustGraph,
    source: int,
    target: int,
    amount: int,
    *,
    max_hops: int,
) -> RouteResult:
    candidate = widest_path(graph, source, target, max_hops=max_hops)
    if candidate is None:
        return RouteResult((), amount, 0)
    nodes, width = candidate
    routed = min(width, amount)
    return RouteResult((RoutePath(nodes, routed),), amount, routed)


def unrestricted_max_flow(graph: TrustGraph, source: int, target: int) -> int:
    if source == target:
        return 0
    residual = graph.available_capacities()
    adjacency: dict[int, set[int]] = {}
    for left, right in list(residual):
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
        residual.setdefault((right, left), 0)
    flow = 0
    while True:
        parent: dict[int, int | None] = {source: None}
        queue = deque([source])
        while queue and target not in parent:
            node = queue.popleft()
            for neighbor in sorted(adjacency.get(node, ())):
                if neighbor not in parent and residual.get((node, neighbor), 0) > 0:
                    parent[neighbor] = node
                    queue.append(neighbor)
        if target not in parent:
            return flow
        bottleneck = 1 << 256
        node = target
        while parent[node] is not None:
            previous = parent[node]
            bottleneck = min(bottleneck, residual[(previous, node)])
            node = previous
        node = target
        while parent[node] is not None:
            previous = parent[node]
            residual[(previous, node)] -= bottleneck
            residual[(node, previous)] = residual.get((node, previous), 0) + bottleneck
            node = previous
        flow += bottleneck


def exact_constrained_oracle(
    graph: TrustGraph,
    source: int,
    target: int,
    *,
    max_hops: int,
    max_paths: int,
    target_amount: int | None = None,
    path_limit: int = 24,
    capacity_limit: int = 100,
) -> RouteResult:
    candidates = list(_all_simple_paths(graph, source, target, max_hops))
    if len(candidates) > path_limit:
        raise ExactOracleLimit(
            f"exact oracle found {len(candidates)} paths; limit is {path_limit}"
        )
    capacities = graph.available_capacities()
    if capacities and max(capacities.values()) > capacity_limit:
        raise ExactOracleLimit(
            f"exact oracle supports normalized capacities <= {capacity_limit}"
        )
    requested = (
        target_amount
        if target_amount is not None
        else unrestricted_max_flow(graph, source, target)
    )
    best_total = 0
    best_paths: tuple[RoutePath, ...] = ()
    for count in range(1, min(max_paths, len(candidates)) + 1):
        for selected in itertools.combinations(candidates, count):
            allocation, total = _best_integer_allocation(
                selected, capacities, requested if target_amount is not None else None
            )
            if total > best_total:
                best_total = total
                best_paths = tuple(
                    RoutePath(path, amount)
                    for path, amount in zip(selected, allocation)
                    if amount > 0
                )
            if target_amount is not None and best_total >= target_amount:
                return RouteResult(best_paths, requested, target_amount)
    return RouteResult(best_paths, requested, min(best_total, requested))


def evaluate_queries(
    graph: TrustGraph,
    queries: Iterable[tuple[int, int, int]],
    *,
    max_hops: int,
    max_paths: int,
) -> tuple[QueryEvaluation, ...]:
    output: list[QueryEvaluation] = []
    for source, target, amount in queries:
        heuristic = bounded_capacity_scaling_route(
            graph, source, target, amount, max_hops=max_hops, max_paths=max_paths
        )
        exact = exact_constrained_oracle(
            graph,
            source,
            target,
            max_hops=max_hops,
            max_paths=max_paths,
            target_amount=amount,
        )
        upper = unrestricted_max_flow(graph, source, target)
        single = single_path_route(graph, source, target, amount, max_hops=max_hops)
        output.append(
            QueryEvaluation(
                source=source,
                target=target,
                amount=amount,
                heuristic_flow=heuristic.routed,
                exact_flow=exact.routed,
                unrestricted_flow=upper,
                widest_flow=single.routed,
                false_negative=exact.complete and not heuristic.complete,
            )
        )
    return tuple(output)


def _threshold_path(
    residual: dict[tuple[int, int], int],
    source: int,
    target: int,
    max_hops: int,
    threshold: int,
) -> tuple[int, ...] | None:
    outgoing: dict[int, list[int]] = {}
    for (left, right), capacity in residual.items():
        if capacity >= threshold:
            outgoing.setdefault(left, []).append(right)
    for neighbors in outgoing.values():
        neighbors.sort()
    queue = deque([(source,)])
    while queue:
        path = queue.popleft()
        if path[-1] == target and len(path) > 1:
            return path
        if len(path) - 1 == max_hops:
            continue
        for neighbor in outgoing.get(path[-1], ()):
            if neighbor not in path:
                queue.append(path + (neighbor,))
    return None


def _all_simple_paths(
    graph: TrustGraph, source: int, target: int, max_hops: int
) -> Iterator[tuple[int, ...]]:
    stack: list[tuple[int, tuple[int, ...]]] = [(source, (source,))]
    while stack:
        node, path = stack.pop()
        if node == target and len(path) > 1:
            yield path
            continue
        if len(path) - 1 == max_hops:
            continue
        neighbors = [neighbor for neighbor, _state in graph.outgoing(node, routable_only=True)]
        for neighbor in reversed(neighbors):
            if neighbor not in path:
                stack.append((neighbor, path + (neighbor,)))


def _remove_cycles(path: Sequence[int]) -> tuple[int, ...]:
    simple: list[int] = []
    positions: dict[int, int] = {}
    for node in path:
        if node in positions:
            keep = positions[node]
            for removed in simple[keep + 1 :]:
                positions.pop(removed, None)
            del simple[keep + 1 :]
        else:
            positions[node] = len(simple)
            simple.append(node)
    return tuple(simple)


def _best_integer_allocation(
    paths: Sequence[tuple[int, ...]],
    capacities: dict[tuple[int, int], int],
    target_amount: int | None,
) -> tuple[tuple[int, ...], int]:
    best_total = 0
    best: tuple[int, ...] = (0,) * len(paths)
    residual = dict(capacities)
    allocation = [0] * len(paths)

    def search(index: int, total: int) -> None:
        nonlocal best_total, best
        if target_amount is not None and total >= target_amount:
            best_total = target_amount
            best = tuple(allocation)
            return
        if index == len(paths):
            if total > best_total:
                best_total = total
                best = tuple(allocation)
            return
        edges = tuple(zip(paths[index], paths[index][1:]))
        maximum = min((residual[edge] for edge in edges), default=0)
        if target_amount is not None:
            maximum = min(maximum, target_amount - total)
        for amount in range(maximum, -1, -1):
            allocation[index] = amount
            for edge in edges:
                residual[edge] -= amount
            search(index + 1, total + amount)
            for edge in edges:
                residual[edge] += amount
            if target_amount is not None and best_total >= target_amount:
                return
        allocation[index] = 0

    search(0, 0)
    return best, best_total
