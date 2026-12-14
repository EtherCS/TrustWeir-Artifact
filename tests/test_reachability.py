import unittest
from itertools import permutations, product

from experiments.graphs import reachable_pair_count, strongly_connected_components
from offchain.graph import EdgeState, TrustGraph


class ReachabilityTest(unittest.TestCase):
    def test_components_with_one_way_links_and_disconnected_cycle(self):
        edges = [(1, 2), (2, 1), (2, 3), (3, 4), (4, 3), (4, 5), (6, 7), (7, 6)]
        graph = TrustGraph({edge: EdgeState(1, 0) for edge in edges})
        # Sources 1 and 2 each reach four peers, 3 and 4 two each, 6 and 7 one each.
        self.assertEqual(reachable_pair_count(graph), 2 * 4 + 2 * 2 + 2)

    def test_depleted_return_edge_only_affects_routable_connectivity(self):
        graph = TrustGraph({(1, 2): EdgeState(7, 0), (2, 1): EdgeState(0, 7)})
        self.assertEqual(strongly_connected_components(graph), [{1, 2}])
        self.assertEqual(reachable_pair_count(graph), 1)

    def test_all_three_vertex_graphs(self):
        # For three vertices a shortest path has either one or two edges.
        pairs = list(permutations((1, 2, 3), 2))
        for states in product((None, EdgeState(0, 1), EdgeState(1, 0)), repeat=len(pairs)):
            edges = {pair: state for pair, state in zip(pairs, states) if state is not None}
            active = {pair for pair, state in edges.items() if state.available}
            expected = sum((s, t) in active or ((s, via) in active and (via, t) in active)
                           for s, t, via in permutations((1, 2, 3)))
            self.assertEqual(reachable_pair_count(TrustGraph(edges)), expected, edges)
