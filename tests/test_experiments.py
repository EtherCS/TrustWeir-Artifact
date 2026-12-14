import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from experiments import e1_dataset, e2_routing, e3_sybil, e4_depletion, e5_fragmentation, e6_gas, e7_contention
from experiments.common import collect_latency_fields, environment_metadata, transaction_end_to_end_latency_ms
from experiments.confidence import confidence_interval
from experiments.runner import run_experiments


class ExperimentTest(unittest.TestCase):
    def test_e6_defaults_to_current_canonical_tuple(self):
        self.assertEqual(e6_gas._aggregation_methods(None), ("canonical-commit",))
        self.assertEqual(
            e6_gas._aggregation_methods(
                ["canonical-commit", "canonical-store", "quadratic-store"]
            ),
            ("canonical-commit", "canonical-store", "quadratic-store"),
        )

    def test_e6_loads_only_matching_pre_gas123_route_baselines(self):
        repository = Path(__file__).resolve().parents[1]
        rows, operations, metadata = e6_gas._load_pre_gas123_baseline(
            repository, True, 8, 8, 64, (1, 4, 8), (4, 8)
        )
        self.assertEqual(len(rows), 56)
        self.assertEqual({row["aggregation"] for row in rows}, {"baseline-canonical", "baseline-quadratic"})
        for method in ("baseline-canonical", "baseline-quadratic"):
            method_rows = [row for row in rows if row["aggregation"] == method]
            self.assertEqual(len(method_rows), 28)
            self.assertEqual(len({(row["case"], row["hops_per_path"], row["path_count"]) for row in method_rows}), 28)
        self.assertIn("timeout_resolution", operations)
        self.assertNotIn("end_to_end_latency_ms", operations["timeout_resolution"])
        self.assertEqual(metadata["tag"], "gas-baseline-v1")
        self.assertFalse(metadata["protocol_matched_to_current"])
        self.assertTrue(all(row["protocol_matched_to_seedpay"] is False for row in rows))
        with self.assertRaises(ValueError):
            e6_gas._load_pre_gas123_baseline(
                repository, True, 4, 3, 12, (1, 3), (4,)
            )

    def test_student_t_confidence_interval(self):
        interval = confidence_interval([1, 2, 3, 4, 5])
        self.assertEqual(interval["samples"], 5)
        self.assertAlmostEqual(interval["mean"], 3.0)
        self.assertAlmostEqual(interval["stddev"], 2.5**0.5)
        self.assertAlmostEqual(interval["ci95_margin"], 1.9629, places=3)

    def test_plot_metric_interval_accepts_legacy_single_seed_rows(self):
        from experiments.plots.paper_figures import _metric_interval

        source = Path("aggregates.csv")
        self.assertEqual(_metric_interval({"admission_rate": "0.75"}, "admission_rate", source), (0.75, 0.75, 0.75))
        self.assertEqual(
            _metric_interval(
                {"admission_rate_mean": "0.75", "admission_rate_ci95_low": "0.5", "admission_rate_ci95_high": "1.0"},
                "admission_rate",
                source,
            ),
            (0.75, 0.5, 1.0),
        )

    def test_machine_metadata_has_hardware_and_toolchain(self):
        metadata = environment_metadata()
        self.assertIn("cpu_model", metadata["hardware"])
        self.assertGreater(metadata["hardware"]["logical_cpu_count"], 0)
        self.assertIn("total_memory_bytes", metadata["hardware"])
        self.assertIn("forge", metadata["toolchain"])

    def test_transaction_latency_is_summarized_from_rpc_and_finalization_timestamps(self):
        transaction = SimpleNamespace(
            rpc_started_at="2026-08-01T00:00:00+00:00",
            finalized_at="2026-08-01T00:00:00.125000+00:00",
        )

        self.assertAlmostEqual(transaction_end_to_end_latency_ms(transaction), 125.0)
        self.assertEqual(
            collect_latency_fields(
                {"operation": {"end_to_end_latency_ms": 125.0, "resolution_end_to_end_latency_ms": 80.0}}
            ),
            [125.0, 80.0],
        )

    def test_e1_characterizes_graph_and_filter_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph = {
                "vertices": [
                    {"id": "a", "agent_count": 1},
                    {"id": "b", "agent_count": 2},
                    {"id": "c", "agent_count": 1},
                ],
                "edges": [
                    {"source": "a", "target": "b", "count": 2, "total_value_wei": 10, "first_block": 1, "last_block": 2},
                    {"source": "b", "target": "a", "count": 1, "total_value_wei": 5, "first_block": 2, "last_block": 2},
                    {"source": "b", "target": "c", "count": 1, "total_value_wei": 5, "first_block": 3, "last_block": 3},
                ],
            }
            quality = {"summary": {"retained": {"transactions": 4}}, "filter_stages": []}
            graph_path = root / "graph.json"
            quality_path = root / "quality.json"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            quality_path.write_text(json.dumps(quality), encoding="utf-8")
            result = e1_dataset.run(graph_path, quality_path)
            self.assertEqual(result.summary["vertices"], 3)
            self.assertEqual(result.summary["largest_strong_component_vertices"], 2)
            self.assertAlmostEqual(result.summary["reciprocal_directed_edge_fraction"], 2 / 3)

    def test_e3_sybil_count_does_not_change_cut_bounded_exposure(self):
        result = e3_sybil.run({"sybil_counts": [1, 100], "cut_capacities": [7]})
        self.assertTrue(result.summary["cut_bound_held"])
        self.assertEqual([row["trustweir_exposure"] for row in result.raw["rows"]], [7, 7])
        self.assertEqual(result.raw["rows"][1]["feedback_count_baseline_exposure"], 700)

    def test_e3_observed_regions_preserve_the_honest_cut(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcdef"]
            edges = [
                {"source": "a", "target": "b", "total_value_wei": 10},
                {"source": "b", "target": "c", "total_value_wei": 10},
                {"source": "c", "target": "d", "total_value_wei": 10},
                {"source": "d", "target": "e", "total_value_wei": 10},
                {"source": "e", "target": "f", "total_value_wei": 10},
                {"source": "f", "target": "a", "total_value_wei": 10},
            ]
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e3_sybil.run({"sybil_counts": [1, 3], "cut_capacities": [7], "observed_topology": {"enabled": True, "region_size": 2, "region_count": 1}}, path)
            observed = [row for row in result.raw["rows"] if row["topology"] == "observed"]
            self.assertEqual(len(observed), 2)
            self.assertTrue(result.summary["observed_cut_unchanged"])
            self.assertTrue(result.summary["observed_cut_bound_held"])

    def test_e2_keeps_every_eligible_attempt_in_utility_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcd"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 10, "first_block": 1, "last_block": 1})
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e2_routing.run(path, {"queries": 3, "h_max": [2], "k_max": [1], "out_degree": 2, "synthetic_sizes": [4]}, 1)
            self.assertEqual(len(result.raw["rows"]), 18)
            self.assertEqual({row["algorithm"] for row in result.raw["rows"]}, {"capacity-scaling", "unscaled-bfs", "repeated-widest"})
            self.assertTrue(all(row["amount"] == row["request_value"] for row in result.raw["rows"]))
            self.assertTrue(all(row["topology_feasible"] for row in result.raw["rows"]))
            self.assertTrue(all(row["unrestricted_flow"] >= row["request_value"] for row in result.raw["rows"]))
            self.assertTrue(all(group["attempts"] == 3 for group in result.raw["aggregates"]))
            self.assertTrue(all(group["topology_feasibility_rate"] == 1.0 for group in result.raw["aggregates"]))
            self.assertTrue(all(group["topology_infeasible_rate"] == 0.0 for group in result.raw["aggregates"]))
            self.assertTrue(all(group["topology_feasible_admission_rate"] == group["admission_rate"] for group in result.raw["aggregates"]))

    def test_e2_runs_baselines_at_middle_and_maximum_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcd"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 10, "first_block": 1, "last_block": 1})
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e2_routing.run(path, {"queries": 1, "h_max": [2, 4, 6], "k_max": [1, 2, 4], "out_degree": 2, "synthetic_sizes": [4]}, 1)
            baseline_bounds = {(row["h_max"], row["k_max"]) for row in result.raw["rows"] if row["algorithm"] == "unscaled-bfs"}
            self.assertEqual(baseline_bounds, {(4, 2), (6, 4)})
            self.assertEqual(result.summary["algorithm_comparison_h_max"], 4)
            self.assertEqual(result.summary["algorithm_comparison_k_max"], 2)

    def test_e2_runs_observed_algorithm_sweep_at_configured_path_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcd"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 10, "first_block": 1, "last_block": 1})
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e2_routing.run(path, {"queries": 1, "h_max": [2, 4, 6], "k_max": [1, 2, 4], "observed_algorithm_k_max": 2, "out_degree": 2, "synthetic_sizes": [4]}, 1)
            observed_baseline_bounds = {(row["h_max"], row["k_max"]) for row in result.raw["rows"] if row["graph"] == "observed" and row["algorithm"] == "unscaled-bfs"}
            self.assertEqual(observed_baseline_bounds, {(2, 2), (4, 2), (6, 2), (6, 4)})
            self.assertEqual(result.summary["observed_algorithm_k_max"], 2)

    def test_e4_constructed_attack_respects_hop_bound(self):
        result = e4_depletion.run({"h_max": [2, 4], "gross_payment_expenditures": [10]})
        self.assertTrue(result.summary["bound_held"])
        self.assertEqual([row["amplification"] for row in result.raw["rows"]], [1.0, 3.0])
        self.assertTrue(all(row["attack_receiver_region"] == "adversarial" for row in result.raw["rows"]))

    def test_e4_observed_attack_respects_hop_bound_and_records_expenditure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcdef"]
            edges = [
                {"source": "a", "target": "b", "total_value_wei": 10},
                {"source": "a", "target": "c", "total_value_wei": 5},
                {"source": "a", "target": "d", "total_value_wei": 4},
                {"source": "b", "target": "e", "total_value_wei": 9},
                {"source": "e", "target": "f", "total_value_wei": 8},
            ]
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e4_depletion.run({"h_max": [2, 4], "gross_payment_expenditures": [10], "observed_expenditure_multipliers": [1.0, 1.5], "observed_topology": {"enabled": True, "attacker_count": 1}}, path)
            observed = [row for row in result.raw["rows"] if row["topology"] == "observed"]
            self.assertTrue(observed)
            self.assertTrue(result.summary["observed_bound_held"])
            self.assertTrue(all(row["attack_receiver_region"] == "adversarial" for row in observed))
            expenditure = next(row for row in observed if row["sweep"] == "expenditure" and row["expenditure_multiplier"] == 1.5)
            self.assertEqual(expenditure["gross_payment_expenditure"], 15)

    def test_e5_equal_budget_targeted_attack(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "graph.json"
            vertices = [{"id": name, "agent_count": 1} for name in "abcdef"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "e"), ("e", "f"), ("b", "a"), ("c", "b"), ("d", "c"), ("e", "d"), ("f", "e")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 1, "first_block": 1, "last_block": 1})
            path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            result = e5_fragmentation.run(path, {"edge_budgets": [1], "edge_budget_fractions": [0.25], "synthetic_sizes": [4], "out_degree": 2, "random_trials": 2}, 1)
            row = next(row for row in result.raw["rows"] if row["graph"] == "observed" and row["depleted_edges"] == 1)
            self.assertEqual(row["depleted_unit_capacity"], 1)
            self.assertGreater(row["targeted_displaced_pairs"], 0)
            self.assertEqual({row["graph"] for row in result.raw["rows"]}, {"observed", "synthetic-4"})

    def test_e7_refresh_improves_admission_under_contention(self):
        result = e7_contention.run({"offered_loads": [8], "indexer_lags": [0], "blocks": 4, "groups": 1, "parallel_paths": 4, "path_capacity": 10, "feedback_delay_blocks": 2, "max_hops": 4, "max_paths": 2, "synthetic_sizes": [8], "out_degree": 3, "transaction_values": [5, 10], "contention_transaction_value": 10, "value_sweep_offered_load": 8, "value_sweep_indexer_lag": 0}, 1)
        rows = result.raw["rows"]
        single = next(row for row in rows if row["sweep"] == "contention" and row["graph"] == "parallel" and row["policy"] == "single-shot" and row["pattern"] == "hotspot")
        retry = next(row for row in rows if row["sweep"] == "contention" and row["graph"] == "parallel" and row["policy"] == "refresh-and-retry" and row["pattern"] == "hotspot")
        self.assertGreater(retry["admission_rate"], single["admission_rate"])
        self.assertGreater(single["stale_route_reverts"], 0)
        self.assertEqual({row["graph"] for row in rows}, {"parallel", "synthetic-8"})
        self.assertEqual({row["transaction_value"] for row in rows if row["sweep"] == "transaction-value"}, {5, 10})

    def test_runner_aggregates_randomized_seeds_and_records_machine(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph_path = root / "graph.json"
            quality_path = root / "quality.json"
            config_path = root / "config.json"
            output = root / "results"
            vertices = [{"id": name, "agent_count": 1} for name in "abcdef"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "e"), ("e", "f"), ("b", "a"), ("c", "b"), ("d", "c"), ("e", "d"), ("f", "e")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 1, "first_block": 1, "last_block": 1})
            graph_path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            quality_path.write_text(json.dumps({"summary": {}, "filter_stages": []}), encoding="utf-8")
            config_path.write_text(json.dumps({"seeds": [11, 12, 13], "graph": "graph.json", "quality_report": "quality.json", "e5": {"edge_budgets": [1], "random_trials": 2}}), encoding="utf-8")
            run_experiments(root, config_path, output, ("e5",))
            aggregate = json.loads((output / "e5" / "raw.json").read_text(encoding="utf-8"))["aggregates"][0]
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(aggregate["seed_count"], 3)
            self.assertIn("random_mean_reachable_fraction_ci95_low", aggregate)
            self.assertTrue((output / "e5" / "seeds" / "11" / "raw.json").exists())
            self.assertEqual(manifest["seeds"], [11, 12, 13])
            self.assertIn("cpu_model", manifest["environment"]["hardware"])
            self.assertIn("completed_at_utc", manifest)
            self.assertIn("e5", manifest["experiment_elapsed_seconds"])

    def test_runner_normalizes_one_randomized_seed_to_aggregate_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph_path = root / "graph.json"
            quality_path = root / "quality.json"
            config_path = root / "config.json"
            output = root / "results"
            vertices = [{"id": name, "agent_count": 1} for name in "abcd"]
            edges = []
            for source, target in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "a"), ("b", "a"), ("c", "b"), ("d", "c"), ("a", "d")):
                edges.append({"source": source, "target": target, "count": 1, "total_value_wei": 1, "first_block": 1, "last_block": 1})
            graph_path.write_text(json.dumps({"vertices": vertices, "edges": edges}), encoding="utf-8")
            quality_path.write_text(json.dumps({"summary": {}, "filter_stages": []}), encoding="utf-8")
            config_path.write_text(json.dumps({"seeds": [11], "graph": "graph.json", "quality_report": "quality.json", "e5": {"edge_budgets": [1], "random_trials": 2}}), encoding="utf-8")
            run_experiments(root, config_path, output, ("e5",))
            aggregate = json.loads((output / "e5" / "raw.json").read_text(encoding="utf-8"))["aggregates"][0]
            self.assertEqual(aggregate["seed_count"], 1)
            self.assertEqual(aggregate["random_mean_reachable_fraction_ci95_margin"], 0.0)
            self.assertTrue((output / "e5" / "aggregates.csv").exists())
            self.assertTrue((output / "e5" / "seeds" / "11" / "raw.json").exists())


if __name__ == "__main__":
    unittest.main()
