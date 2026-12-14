"""Small orchestration layer for the claim-focused E1--E8 experiment suite."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Mapping

from experiments import e1_dataset, e2_routing, e3_sybil, e4_depletion, e5_fragmentation, e6_gas, e7_contention, e8_receipt_liveness
from experiments.common import ExperimentResult, environment_metadata, git_revision, load_json, sha256_file, write_json, write_rows
from experiments.confidence import aggregate_rows


EXPERIMENTS = tuple(f"e{index}" for index in range(1, 9))
RANDOMIZED_EXPERIMENTS = {"e2", "e5", "e7"}
CONFIDENCE_SPECIFICATIONS = {
    "e2": {
        "source": "aggregates",
        "groups": ("graph", "algorithm", "h_max", "k_max"),
        "metrics": ("admission_rate", "topology_feasibility_rate", "topology_infeasible_rate", "topology_feasible_rejection_rate", "topology_feasible_admission_rate", "single_path_admission_rate", "mean_attainable_flow_ratio", "p50_latency_us", "p95_latency_us", "p99_latency_us", "mean_path_count", "mean_edge_occurrences", "mean_witness_text_bytes"),
    },
    "e5": {
        "source": "rows",
        "groups": ("graph", "vertices", "directed_edges", "depleted_edges", "depleted_edge_fraction"),
        "metrics": ("targeted_reachable_fraction", "targeted_displaced_pairs", "random_mean_reachable_fraction", "random_mean_displaced_pairs", "targeted_over_random_damage"),
    },
    "e7": {
        "source": "rows",
        "groups": ("sweep", "graph", "vertices", "pattern", "offered_transactions_per_block", "indexer_lag_blocks", "policy", "transaction_value", "h_max", "k_max"),
        "metrics": ("admission_rate", "committed_value_per_block", "stale_revert_rate", "mean_submission_attempts_for_success"),
    },
}


def run_experiments(repository: Path, config_path: Path, output_directory: Path, selected: Iterable[str] = EXPERIMENTS) -> dict[str, object]:
    run_started_at = datetime.now(UTC)
    run_started = time.perf_counter()
    configuration = load_json(config_path)
    if not isinstance(configuration, Mapping):
        raise ValueError("experiment configuration must be a JSON object")
    chosen = tuple(dict.fromkeys(name.lower() for name in selected))
    unknown = set(chosen) - set(EXPERIMENTS)
    if unknown:
        raise ValueError(f"unknown experiments: {', '.join(sorted(unknown))}")
    seeds = _configured_seeds(configuration)
    seed = seeds[0]
    graph_path = repository / str(configuration.get("graph", "dataset/scripts/json/owner_to_owner_interaction_graph.json"))
    quality_path = repository / str(configuration.get("quality_report", "dataset/scripts/json/owner_to_owner_data_quality_report.json"))
    output_directory.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "trustweir-experiment-run/v1",
        "seed": seed,
        "seeds": list(seeds),
        "selected": list(chosen),
        "randomized_experiments": sorted(RANDOMIZED_EXPERIMENTS.intersection(chosen)),
        "started_at_utc": run_started_at.isoformat(),
        "configuration": configuration,
        "configuration_sha256": sha256_file(config_path),
        "inputs": {"graph": {"path": str(graph_path), "sha256": sha256_file(graph_path)}, "quality_report": {"path": str(quality_path), "sha256": sha256_file(quality_path)}},
        "git": git_revision(repository),
        "environment": environment_metadata(),
    }
    write_json(output_directory / "manifest.json", manifest)
    summaries: dict[str, object] = {}
    durations: dict[str, float] = {}
    for name in chosen:
        experiment_started = time.perf_counter()
        section = configuration.get(name, {})
        if not isinstance(section, Mapping):
            raise ValueError(f"configuration section {name} must be an object")
        if name in RANDOMIZED_EXPERIMENTS:
            result = _run_seeded(name, repository, graph_path, quality_path, section, seeds, output_directory / name)
        else:
            result = _run_one(name, repository, graph_path, quality_path, section, seed)
        elapsed = time.perf_counter() - experiment_started
        result = ExperimentResult(result.raw, {**result.summary, "elapsed_seconds": elapsed})
        _write_result(output_directory / name, result)
        summaries[name] = result.summary
        durations[name] = elapsed
        print(f"{name}: complete")
    run_elapsed = time.perf_counter() - run_started
    manifest["completed_at_utc"] = datetime.now(UTC).isoformat()
    manifest["elapsed_seconds"] = run_elapsed
    manifest["experiment_elapsed_seconds"] = durations
    write_json(output_directory / "manifest.json", manifest)
    combined = {"manifest": str(output_directory / "manifest.json"), "elapsed_seconds": run_elapsed, "summaries": summaries}
    write_json(output_directory / "summary.json", combined)
    return combined


def _run_one(name: str, repository: Path, graph_path: Path, quality_path: Path, config: Mapping[str, object], seed: int) -> ExperimentResult:
    if name == "e1":
        return e1_dataset.run(graph_path, quality_path)
    if name == "e2":
        return e2_routing.run(graph_path, config, seed)
    if name == "e3":
        return e3_sybil.run(config, graph_path)
    if name == "e4":
        return e4_depletion.run(config, graph_path)
    if name == "e5":
        return e5_fragmentation.run(graph_path, config, seed)
    if name == "e6":
        return e6_gas.run(repository, config)
    if name == "e7":
        return e7_contention.run(config, seed)
    if name == "e8":
        return e8_receipt_liveness.run(repository, config)
    raise AssertionError(name)


def _run_seeded(name: str, repository: Path, graph_path: Path, quality_path: Path, config: Mapping[str, object], seeds: tuple[int, ...], directory: Path) -> ExperimentResult:
    seeded: list[tuple[int, ExperimentResult]] = []
    for seed in seeds:
        started = time.perf_counter()
        result = _run_one(name, repository, graph_path, quality_path, config, seed)
        result = ExperimentResult(result.raw, {**result.summary, "seed": seed, "elapsed_seconds": time.perf_counter() - started})
        _write_result(directory / "seeds" / str(seed), result)
        seeded.append((seed, result))
    return _combine_seeded_results(name, seeded)


def _combine_seeded_results(name: str, seeded: list[tuple[int, ExperimentResult]]) -> ExperimentResult:
    specification = CONFIDENCE_SPECIFICATIONS[name]
    source_key = str(specification["source"])
    raw_rows: list[dict[str, object]] = []
    seed_level_rows: list[dict[str, object]] = []
    for seed, result in seeded:
        if not isinstance(result.raw, Mapping):
            raise ValueError(f"{name} raw result must be an object")
        for row in result.raw.get("rows", []):
            raw_rows.append({**row, "seed": seed})
        for row in result.raw.get(source_key, []):
            seed_level_rows.append({**row, "seed": seed})
    intervals = aggregate_rows(seed_level_rows, specification["groups"], specification["metrics"])
    first_summary = dict(seeded[0][1].summary)
    first_summary.pop("seed", None)
    first_summary.pop("elapsed_seconds", None)
    first_summary["seeds"] = [seed for seed, _result in seeded]
    first_summary["seed_count"] = len(seeded)
    first_summary["confidence_level"] = 0.95
    first_summary["confidence_method"] = "two-sided Student-t interval over independent seed-level metrics"
    first_summary["per_seed_summaries"] = {str(seed): result.summary for seed, result in seeded}
    first_summary["aggregate_rows"] = len(intervals)
    if name == "e2":
        first_summary.pop("routing_latency_us", None)
        utility_algorithm = str(first_summary.get("utility_algorithm", "capacity-scaling"))
        first_summary["best_observed_admission_rate"] = max((float(row["admission_rate_mean"]) for row in intervals if row["graph"] == "observed" and row["algorithm"] == utility_algorithm), default=0.0)
        first_summary["best_observed_topology_feasible_admission_rate"] = max((float(row["topology_feasible_admission_rate_mean"]) for row in intervals if row["graph"] == "observed" and row["algorithm"] == utility_algorithm), default=0.0)
    elif name == "e5":
        first_summary["maximum_targeted_displaced_pair_fraction"] = max((1.0 - float(row["targeted_reachable_fraction_mean"]) for row in intervals if row["graph"] == "observed"), default=0.0)
        first_summary["maximum_random_mean_displaced_pair_fraction"] = max((1.0 - float(row["random_mean_reachable_fraction_mean"]) for row in intervals if row["graph"] == "observed"), default=0.0)
    elif name == "e7":
        grouped: dict[tuple[object, ...], dict[str, float]] = {}
        for row in intervals:
            key = (row["sweep"], row["graph"], row["pattern"], row["offered_transactions_per_block"], row["indexer_lag_blocks"], row["transaction_value"])
            grouped.setdefault(key, {})[str(row["policy"])] = float(row["admission_rate_mean"])
        first_summary["maximum_retry_admission_gain"] = max((values.get("refresh-and-retry", 0.0) - values.get("single-shot", 0.0) for values in grouped.values()), default=0.0)
        first_summary["maximum_stale_revert_rate"] = max((float(row["stale_revert_rate_mean"]) for row in intervals), default=0.0)
    raw = {"rows": raw_rows, "per_seed_aggregates": seed_level_rows, "aggregates": intervals}
    return ExperimentResult(raw, first_summary)


def _configured_seeds(configuration: Mapping[str, object]) -> tuple[int, ...]:
    raw = configuration.get("seeds")
    if raw is None:
        return (int(configuration.get("seed", 2027)),)
    if not isinstance(raw, list) or not raw:
        raise ValueError("seeds must be a nonempty array")
    seeds = tuple(int(value) for value in raw)
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique")
    return seeds


def _write_result(directory: Path, result: ExperimentResult) -> None:
    write_json(directory / "raw.json", result.raw)
    write_json(directory / "summary.json", result.summary)
    if isinstance(result.raw, Mapping):
        for key in ("rows", "route_rows", "baseline_rows", "per_seed_aggregates", "aggregates"):
            rows = result.raw.get(key)
            if isinstance(rows, list) and all(isinstance(row, Mapping) for row in rows):
                write_rows(directory / f"{key}.csv", rows)
