import json
import unittest
from pathlib import Path

from experiments.e3_sybil import _select_regions
from experiments.graphs import load_observed_graph


class RegionSelectionTest(unittest.TestCase):
    def test_frozen_regions_and_disjoint_sensitivity(self):
        root = Path(__file__).resolve().parents[1]
        config = json.loads((root / "experiments/configs/paper.json").read_text())
        graph, _, _ = load_observed_graph(root / config["graph"])
        original = _select_regions(graph, 8, 5)
        self.assertEqual([seed for seed, _ in original], [877, 743, 695, 173, 46])
        self.assertTrue(original[0][1] & original[3][1] & original[4][1])
        disjoint = _select_regions(graph, 8, 5, disjoint=True)
        self.assertEqual(len(disjoint), 5)
        self.assertEqual(len(set().union(*(members for _, members in disjoint))), 40)
