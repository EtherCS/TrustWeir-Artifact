"""E3: measure cut-bounded exposure while scaling an internal Sybil region."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from experiments.common import ExperimentResult, ratio
from experiments.graphs import clone_graph, load_observed_graph
from offchain.graph import EdgeState, TrustGraph
from offchain.pathfinder import unrestricted_max_flow


def run(config: Mapping[str, object], graph_path: Path | None = None) -> ExperimentResult:
    sybil_counts = [int(value) for value in config.get("sybil_counts", [1, 10, 100, 1_000, 10_000])]
    cut_capacities = [int(value) for value in config.get("cut_capacities", [10, 100])]
    rows: list[dict[str, object]] = []
    for cut_capacity in cut_capacities:
        for sybil_count in sybil_counts:
            graph, source, sink = _sybil_region(sybil_count, cut_capacity)
            exposure = unrestricted_max_flow(graph, source, sink)
            rows.append(
                {
                    "sybil_identities": sybil_count,
                    "topology": "synthetic",
                    "honest_to_adversarial_cut_capacity": cut_capacity,
                    "trustweir_exposure": exposure,
                    "trustweir_bound_utilization": ratio(exposure, cut_capacity),
                    "feedback_count_baseline_exposure": cut_capacity * sybil_count,
                    "volume_baseline_exposure": cut_capacity * sybil_count,
                }
            )
    observed_rows: list[dict[str, object]] = []
    observed_options = _observed_options(config)
    if observed_options["enabled"]:
        if graph_path is None:
            raise ValueError("E3 observed_topology requires the observed graph path")
        observed_graph, _addresses, _payload = load_observed_graph(graph_path)
        observed_rows = _run_observed(observed_graph, sybil_counts, observed_options)
        rows.extend(observed_rows)
    synthetic_rows = [row for row in rows if row.get("topology") == "synthetic"]
    invariant = all(int(row["trustweir_exposure"]) <= int(row["honest_to_adversarial_cut_capacity"]) for row in rows)
    summary = {
        "measurements": len(rows),
        "synthetic_measurements": len(synthetic_rows),
        "observed_measurements": len(observed_rows),
        "maximum_sybil_identities": max(sybil_counts, default=0),
        "cut_bound_held": invariant,
        "synthetic_cut_bound_held": all(int(row["trustweir_exposure"]) <= int(row["honest_to_adversarial_cut_capacity"]) for row in synthetic_rows),
        "observed_cut_bound_held": all(int(row["trustweir_exposure"]) <= int(row["honest_to_adversarial_cut_capacity"]) for row in observed_rows),
        "observed_cut_unchanged": all(bool(row.get("cut_unchanged", True)) for row in observed_rows),
        "maximum_bound_utilization": max((float(row["trustweir_bound_utilization"]) for row in rows), default=0.0),
        "note": "Synthetic and observed-topology variants add capacity only inside the adversarial region. The observed variant selects regions from the Ethereum-derived graph, records the honest-to-adversarial cut, and appends Sybil nodes without adding honest-to-Sybil edges. Count/volume baselines grant one cut-sized allocation per Sybil identity.",
    }
    return ExperimentResult({"rows": rows}, summary)


def _observed_options(config: Mapping[str, object]) -> dict[str, int | bool]:
    raw = config.get("observed_topology", {})
    if isinstance(raw, Mapping):
        enabled = bool(raw.get("enabled", False))
        disjoint = bool(raw.get("disjoint", False))
        region_size = int(raw.get("region_size", 8))
        region_count = int(raw.get("region_count", 5))
        internal_capacity_multiplier = int(raw.get("internal_capacity_multiplier", 2))
    else:
        enabled = bool(raw)
        disjoint = False
        region_size = 8
        region_count = 5
        internal_capacity_multiplier = 2
    if enabled and (region_size < 1 or region_count < 1 or internal_capacity_multiplier < 1):
        raise ValueError("E3 observed_topology region and capacity parameters must be positive")
    return {"enabled": enabled, "disjoint": disjoint, "region_size": region_size, "region_count": region_count, "internal_capacity_multiplier": internal_capacity_multiplier}


def _run_observed(graph: TrustGraph, sybil_counts: list[int], options: Mapping[str, int | bool]) -> list[dict[str, object]]:
    regions = _select_regions(
        graph, int(options["region_size"]), int(options["region_count"]),
        disjoint=bool(options.get("disjoint", False)),
    )
    rows: list[dict[str, object]] = []
    for region_id, (region_seed, region) in enumerate(regions):
        cut_capacity = _cut_capacity(graph, region)
        if cut_capacity <= 0:
            continue
        base_graph, super_source, super_sink, anchor = _measurement_graph(graph, region, cut_capacity)
        baseline_exposure = unrestricted_max_flow(base_graph, super_source, super_sink)
        next_sybil = max(base_graph.nodes(), default=0) + 1
        internal_capacity = cut_capacity * int(options["internal_capacity_multiplier"])
        for sybil_count in sybil_counts:
            trial = clone_graph(base_graph)
            sybil_nodes = range(next_sybil, next_sybil + sybil_count)
            for sybil in sybil_nodes:
                trial.update_edge(anchor, sybil, EdgeState(internal_capacity, 0))
                trial.update_edge(sybil, super_sink, EdgeState(cut_capacity, 0))
            exposure = unrestricted_max_flow(trial, super_source, super_sink)
            cut_after = _cut_capacity(trial, region | set(sybil_nodes))
            rows.append(
                {
                    "topology": "observed",
                    "region_id": region_id,
                    "region_seed": region_seed,
                    "region_vertices": len(region),
                    "region_members": sorted(region),
                    "sybil_identities": sybil_count,
                    "honest_to_adversarial_cut_capacity": cut_capacity,
                    "cut_capacity_before": cut_capacity,
                    "cut_capacity_after": cut_after,
                    "cut_unchanged": cut_after == cut_capacity,
                    "baseline_exposure": baseline_exposure,
                    "trustweir_exposure": exposure,
                    "trustweir_bound_utilization": ratio(exposure, cut_capacity),
                    "feedback_count_baseline_exposure": cut_capacity * sybil_count,
                    "volume_baseline_exposure": cut_capacity * sybil_count,
                    "appended_internal_capacity": internal_capacity * sybil_count,
                }
            )
    return rows


def _select_regions(graph: TrustGraph, region_size: int, region_count: int, *, disjoint: bool = False) -> list[tuple[int, set[int]]]:
    nodes = graph.nodes()
    inbound_capacity = {node: 0 for node in nodes}
    adjacency = {node: set() for node in nodes}
    for source, target, state in graph.edges():
        inbound_capacity[target] += state.available
        adjacency[source].add(target)
        adjacency[target].add(source)
    ranked = sorted(nodes, key=lambda node: (-inbound_capacity[node], -len(adjacency[node]), node))
    regions: list[tuple[int, set[int]]] = []
    used: set[int] = set()
    for seed in ranked:
        if seed in used:
            continue
        # The original experiment excluded previous members when choosing
        # the next seed but allowed previously visited neighbors. The optional
        # disjoint run also excludes previous members during expansion.
        excluded = used if disjoint else set()
        region = {seed}
        frontier = set(adjacency[seed])
        while len(region) < region_size:
            candidates = sorted(frontier - region - excluded, key=lambda node: (-inbound_capacity[node], -len(adjacency[node]), node))
            if not candidates:
                candidates = [node for node in ranked if node not in region and node not in excluded]
            if not candidates:
                break
            chosen = candidates[0]
            region.add(chosen)
            frontier.update(adjacency[chosen])
        if disjoint and len(region) != region_size:
            continue
        if _cut_capacity(graph, region) <= 0:
            continue
        regions.append((seed, region))
        used.update(region)
        if len(regions) == region_count:
            break
    if disjoint and len(regions) != region_count:
        raise ValueError("E3 could not find the requested number of disjoint regions")
    if not regions:
        raise ValueError("E3 could not select an observed region with a nonzero honest-to-adversarial cut")
    return regions


def _cut_capacity(graph: TrustGraph, region: set[int]) -> int:
    return sum(state.available for source, target, state in graph.edges() if source not in region and target in region)


def _measurement_graph(graph: TrustGraph, region: set[int], cut_capacity: int) -> tuple[TrustGraph, int, int, int]:
    measurement = clone_graph(graph)
    maximum_node = max(measurement.nodes(), default=0)
    super_source = maximum_node + 1
    super_sink = maximum_node + 2
    boundary_sources: dict[int, int] = {}
    for source, target, state in graph.edges():
        if source not in region and target in region:
            boundary_sources[source] = boundary_sources.get(source, 0) + state.available
    for source, capacity in boundary_sources.items():
        measurement.update_edge(super_source, source, EdgeState(capacity, 0))
    for node in region:
        measurement.update_edge(node, super_sink, EdgeState(cut_capacity, 0))
    anchor = max(region, key=lambda node: (sum(state.available for _target, state in measurement.outgoing(node, routable_only=True)), -node))
    return measurement, super_source, super_sink, anchor


def _sybil_region(sybil_count: int, cut_capacity: int) -> tuple[TrustGraph, int, int]:
    if sybil_count <= 0 or cut_capacity <= 0:
        raise ValueError("Sybil count and cut capacity must be positive")
    source = 1
    gate = 2
    first_sybil = 3
    sink = first_sybil + sybil_count
    graph = TrustGraph()
    graph.update_edge(source, gate, EdgeState(cut_capacity, 0))
    for offset in range(sybil_count):
        sybil = first_sybil + offset
        graph.update_edge(gate, sybil, EdgeState(cut_capacity, 0))
        graph.update_edge(sybil, sink, EdgeState(cut_capacity, 0))
    return graph, source, sink
