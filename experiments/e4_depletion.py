"""E4: exercise the gross-payment-bounded H_max-1 depletion claim."""

from __future__ import annotations

from dataclasses import dataclass
from collections import deque
from pathlib import Path
from typing import Mapping

from experiments.common import ExperimentResult, ratio
from experiments.graphs import clone_graph, load_observed_graph
from offchain.graph import EdgeState, TrustGraph


@dataclass(frozen=True, slots=True)
class AttackRoute:
    nodes: tuple[int, ...]
    bottleneck: int
    honest_edge_count: int


def run(config: Mapping[str, object], graph_path: Path | None = None) -> ExperimentResult:
    hop_limits = [int(value) for value in config.get("h_max", [2, 3, 4, 6, 8])]
    expenditures = [int(value) for value in config.get("gross_payment_expenditures", [10, 100])]
    expenditure_multipliers = [float(value) for value in config.get("observed_expenditure_multipliers", [1.0, 1.5, 2.0])]
    rows: list[dict[str, object]] = []
    for max_hops in hop_limits:
        for expenditure in expenditures:
            graph, adversarial, source, target = _worst_case_graph(max_hops, expenditure)
            route = maximum_depletion_route(graph, adversarial, source, target, max_hops)
            if route is None:
                raise RuntimeError("constructed depletion graph has no route")
            depleted = route.honest_edge_count * route.bottleneck
            amplification = ratio(depleted, expenditure)
            rows.append(
                {
                    "topology": "synthetic",
                    "sweep": "synthetic",
                    "h_max": max_hops,
                    "gross_payment_expenditure": expenditure,
                    "depleted_honest_capacity": depleted,
                    "amplification": amplification,
                    "formal_bound": max_hops - 1,
                    "bound_slack": max_hops - 1 - amplification,
                    "route": list(route.nodes),
                    "attack_receiver_region": "adversarial",
                    "capacity_formation_mode": "prior-positive-paid-interaction",
                }
            )
    observed_rows: list[dict[str, object]] = []
    observed_options = _observed_options(config)
    if observed_options["enabled"]:
        if graph_path is None:
            raise ValueError("E4 observed_topology requires the observed graph path")
        observed_graph, _addresses, _payload = load_observed_graph(graph_path)
        observed_rows = _run_observed(observed_graph, hop_limits, expenditure_multipliers, observed_options)
        rows.extend(observed_rows)
    held = all(float(row["amplification"]) <= int(row["formal_bound"]) for row in rows)
    synthetic_rows = [row for row in rows if row.get("topology") == "synthetic"]
    summary = {
        "measurements": len(rows),
        "synthetic_measurements": len(synthetic_rows),
        "observed_measurements": len(observed_rows),
        "bound_held": held,
        "synthetic_bound_held": all(float(row["amplification"]) <= int(row["formal_bound"]) for row in synthetic_rows),
        "observed_bound_held": all(float(row["amplification"]) <= int(row["formal_bound"]) for row in observed_rows),
        "observed_attacker_count": len({row["attacker"] for row in observed_rows}),
        "maximum_measured_amplification": max((float(row["amplification"]) for row in rows), default=0.0),
        "maximum_h_max": max(hop_limits, default=0),
        "note": "Every row starts from capacity created one-for-one by a prior positively resolved adversarial-to-honest payment and charges that gross payment expenditure to the preparation prefix. The attack receiver is assigned to the adversarial region, so the attacking payment is not another adversarial-to-honest outlay. Synthetic rows attain the tight H_max-1 construction. Ethereum-derived rows select high-outdegree attackers, choose an ingress with the deepest reachable bounded continuation, and vary the paid ingress amount while preserving the downstream topology.",
    }
    return ExperimentResult({"rows": rows}, summary)


def _observed_options(config: Mapping[str, object]) -> dict[str, int | bool]:
    raw = config.get("observed_topology", {})
    if isinstance(raw, Mapping):
        enabled = bool(raw.get("enabled", False))
        attacker_count = int(raw.get("attacker_count", 5))
    else:
        enabled = bool(raw)
        attacker_count = 5
    if enabled and attacker_count < 1:
        raise ValueError("E4 observed_topology attacker_count must be positive")
    return {"enabled": enabled, "attacker_count": attacker_count}


def _run_observed(graph: TrustGraph, hop_limits: list[int], expenditure_multipliers: list[float], options: Mapping[str, int | bool]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    route_horizon = max(hop_limits, default=1)
    for attacker in _select_attackers(graph, int(options["attacker_count"]), route_horizon):
        ingress = _best_ingress(graph, attacker, route_horizon)
        if ingress is None:
            continue
        ingress_target, ingress_state = ingress
        restricted = _restrict_attacker(graph, attacker, ingress_target)
        base_expenditure = ingress_state.available
        if base_expenditure <= 0:
            continue
        targets = _targets_by_hop(restricted, attacker, max(hop_limits, default=1))
        if not targets:
            continue
        max_hops = max(hop_limits, default=1)
        for hop_limit in hop_limits:
            target = _target_for_hop(targets, hop_limit)
            if target is None:
                continue
            route = maximum_depletion_route(restricted, {attacker, target}, attacker, target, hop_limit)
            if route is None:
                continue
            depleted = route.honest_edge_count * route.bottleneck
            rows.append(_observed_row(attacker, ingress_target, target, hop_limit, base_expenditure, depleted, route, options, "hop"))
        target = _target_for_hop(targets, max_hops)
        if target is None:
            continue
        for multiplier in expenditure_multipliers:
            if multiplier <= 0:
                raise ValueError("E4 observed expenditure multipliers must be positive")
            expenditure = round(base_expenditure * multiplier)
            trial = clone_graph(restricted)
            trial.update_edge(attacker, ingress_target, EdgeState(expenditure, ingress_state.reserved))
            route = maximum_depletion_route(trial, {attacker, target}, attacker, target, max_hops)
            if route is None:
                continue
            depleted = route.honest_edge_count * route.bottleneck
            rows.append(_observed_row(attacker, ingress_target, target, max_hops, expenditure, depleted, route, options, "expenditure", multiplier))
    return rows


def _observed_row(attacker: int, ingress_target: int, target: int, max_hops: int, expenditure: int, depleted: int, route: AttackRoute, options: Mapping[str, int | bool], sweep: str, expenditure_multiplier: float = 1.0) -> dict[str, object]:
    return {
        "topology": "observed",
        "sweep": sweep,
        "attacker": attacker,
        "ingress_target": ingress_target,
        "target": target,
        "attack_receiver_region": "adversarial",
        "h_max": max_hops,
        "gross_payment_expenditure": expenditure,
        "expenditure_multiplier": expenditure_multiplier,
        "depleted_honest_capacity": depleted,
        "amplification": ratio(depleted, expenditure),
        "formal_bound": max_hops - 1,
        "bound_slack": max_hops - 1 - ratio(depleted, expenditure),
        "honest_edge_count": route.honest_edge_count,
        "route_bottleneck": route.bottleneck,
        "route": list(route.nodes),
        "capacity_formation_mode": "prior-positive-paid-interaction",
    }


def _select_attackers(graph: TrustGraph, count: int, max_hops: int) -> list[int]:
    candidates = []
    for node in graph.nodes():
        outgoing = list(graph.outgoing(node, routable_only=True))
        depth = max((_reachable_depth(graph, target, node, max_hops - 1) for target, _state in outgoing), default=0)
        if depth > 0:
            candidates.append((node, outgoing, depth))
    ranked = sorted(candidates, key=lambda item: (-len(item[1]), -item[2], -sum(state.available for _target, state in item[1]), item[0]))
    return [node for node, _outgoing, _depth in ranked[:count]]


def _best_ingress(graph: TrustGraph, source: int, max_hops: int) -> tuple[int, EdgeState] | None:
    candidates = [(target, state) for target, state in graph.outgoing(source, routable_only=True)]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (_reachable_depth(graph, item[0], source, max_hops - 1), item[1].available, -item[0]))


def _reachable_depth(graph: TrustGraph, source: int, excluded: int, max_hops: int) -> int:
    distances = {source: 0}
    queue = deque([source])
    while queue:
        node = queue.popleft()
        if distances[node] == max_hops:
            continue
        for target, _state in graph.outgoing(node, routable_only=True):
            if target == excluded or target in distances:
                continue
            distances[target] = distances[node] + 1
            queue.append(target)
    return max(distances.values(), default=0)


def _restrict_attacker(graph: TrustGraph, attacker: int, selected_target: int) -> TrustGraph:
    restricted = clone_graph(graph)
    for target, state in graph.outgoing(attacker):
        if target != selected_target:
            restricted.update_edge(attacker, target, EdgeState(0, state.reserved))
    return restricted


def _targets_by_hop(graph: TrustGraph, source: int, max_hops: int) -> dict[int, list[int]]:
    distances = {source: 0}
    queue = deque([source])
    while queue:
        node = queue.popleft()
        if distances[node] == max_hops:
            continue
        for target, _state in graph.outgoing(node, routable_only=True):
            if target not in distances:
                distances[target] = distances[node] + 1
                queue.append(target)
    return {distance: sorted(node for node, value in distances.items() if value == distance) for distance in range(1, max_hops + 1)}


def _target_for_hop(targets: Mapping[int, list[int]], hop_limit: int) -> int | None:
    available = [distance for distance, candidates in targets.items() if distance <= hop_limit and candidates]
    if not available:
        return None
    return targets[max(available)][0]


def maximum_depletion_route(graph: TrustGraph, adversarial: set[int], source: int, target: int, max_hops: int) -> AttackRoute | None:
    best: AttackRoute | None = None
    stack: list[tuple[int, tuple[int, ...], int, int]] = [(source, (source,), 1 << 256, 0)]
    while stack:
        node, path, bottleneck, honest_edges = stack.pop()
        if node == target and len(path) > 1:
            candidate = AttackRoute(path, bottleneck, honest_edges)
            if best is None or candidate.honest_edge_count * candidate.bottleneck > best.honest_edge_count * best.bottleneck:
                best = candidate
            continue
        if len(path) - 1 == max_hops:
            continue
        neighbors = list(graph.outgoing(node, routable_only=True))
        for neighbor, state in reversed(neighbors):
            if neighbor in path:
                continue
            stack.append((neighbor, path + (neighbor,), min(bottleneck, state.available), honest_edges + int(node not in adversarial)))
    return best


def _worst_case_graph(max_hops: int, resource: int) -> tuple[TrustGraph, set[int], int, int]:
    if max_hops < 1 or resource <= 0:
        raise ValueError("hop bound and resource must be positive")
    graph = TrustGraph()
    source = 1
    target = max_hops + 1
    for node in range(source, target):
        graph.update_edge(node, node + 1, EdgeState(resource, 0))
    # A short decoy verifies that the attack pathfinder optimizes depleted honest edges.
    decoy = target + 1
    graph.update_edge(source, decoy, EdgeState(resource, 0))
    graph.update_edge(decoy, target, EdgeState(resource, 0))
    return graph, {source, target}, source, target
