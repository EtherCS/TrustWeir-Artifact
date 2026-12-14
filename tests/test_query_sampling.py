import unittest

from experiments.e2_routing import _queries
from experiments.graphs import random_strong_graph


class QuerySamplingTest(unittest.TestCase):
    def test_synthetic_index_matches_enumerated_pairs(self):
        for size in (2, 7, 32):
            for seed in (2027, 2028):
                graph = random_strong_graph(size, 4, seed)
                self.assertEqual(
                    _queries(graph, 40, seed, 50, synthetic=True),
                    _queries(graph, 40, seed, 50),
                )
