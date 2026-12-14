"""Regression checks for deterministic route reuse in E7."""

import unittest
from unittest.mock import patch

from experiments import e7_contention as e7
from experiments.graphs import random_strong_graph


class ContentionCacheTest(unittest.TestCase):
    def test_matches_uncached_scenarios(self):
        graph = random_strong_graph(24, 4, 2028, minimum_capacity=5, maximum_capacity=30)
        pairs = [(4, 24), (11, 4), (17, 24), (9, 16)]
        # Reference counts from the original per-request simulation, including
        # lag beyond the retained history and feedback releases every two blocks.
        for pattern, lag, retry, admitted, stale, retries, submissions in (
            ("uniform", 0, True, 56, 60, 36, 92),
            ("uniform", 2, False, 21, 129, 0, 21),
            ("uniform", 4, True, 56, 15, 51, 65),
            ("hotspot", 1, True, 16, 19, 15, 19),
            ("hotspot", 17, False, 5, 155, 0, 5),
        ):
            with self.subTest(pattern=pattern, lag=lag, retry=retry):
                row = e7._scenario("contention", "synthetic-24", graph, pairs, pattern,
                                   20, lag, retry, 10, 4, 4, 8, 2)
                self.assertEqual(row["attempted"], 160)
                self.assertEqual(row["admitted"], admitted)
                self.assertEqual(row["stale_route_reverts"], stale)
                self.assertEqual(row["retries"], retries)
                self.assertEqual(row["mean_submission_attempts_for_success"], submissions / admitted)

    def test_live_path_matches_fresh_search_across_thresholds(self):
        graph, pairs = e7._parallel_graph(1, 3, 25)
        pair = pairs[0]
        cache = {}
        search = e7.bounded_capacity_scaling_route
        with patch.object(e7, "bounded_capacity_scaling_route", wraps=search) as calls:
            for _ in range(16):
                expected = search(graph, *pair, 5, max_hops=2, max_paths=3)
                actual = e7._refresh_route(graph, pair, 5, 2, 3, cache)
                self.assertEqual(actual, expected)
                if actual.complete:
                    self.assertTrue(e7._admit(graph, actual))
            self.assertLess(calls.call_count, 16)

    def test_failed_refresh_expires_before_release(self):
        graph, pairs = e7._parallel_graph(1, 1, 10)
        search = e7.bounded_capacity_scaling_route
        with patch.object(e7, "bounded_capacity_scaling_route", wraps=search) as calls:
            row = e7._scenario("contention", "parallel", graph, pairs, "hotspot",
                               40, 0, True, 10, 2, 1, 3, 2)
        self.assertEqual(calls.call_count, 6)  # One snapshot and one failed refresh per block.
        self.assertEqual(row["admitted"], 2)
        self.assertEqual(row["stale_route_reverts"], 78)

    def test_pruning_preserves_search_with_reservations(self):
        graph = random_strong_graph(60, 4, 2027)
        pairs = [(1, 44), (12, 31), (7, 8)]
        filtered = e7._routing_subgraph(graph, pairs, 4)
        self.assertLess(len(filtered), len(graph))
        for amount in (13, 51, 1, 40, 5):
            for pair in pairs:
                expected = e7.bounded_capacity_scaling_route(graph, *pair, amount, max_hops=4, max_paths=4)
                actual = e7.bounded_capacity_scaling_route(filtered, *pair, amount, max_hops=4, max_paths=4)
                self.assertEqual(actual, expected)
                if actual.complete:
                    self.assertTrue(e7._admit(graph, expected))
                    self.assertTrue(e7._admit(filtered, actual))
